"""行情引擎。

职责边界：把"拉数据"和"推数据"彻底分开。

* **拉**：后台线程按固定间隔批量拉取自选股行情（东财批量接口，100 只/次），
  结果写入内存缓存。拉取失败不影响上一份缓存，前端继续看到最后一次有效数据。
* **推**：任意数量的 WebSocket 客户端订阅缓存。缓存一变就广播。

这样做的原因是免费源的快照粒度是 3 秒，而前端希望每秒都有反馈。
真正做到"每秒推送"，靠的是引擎把同一份快照按秒推给前端，
而不是把请求频率提到 1 秒去反复拉同一个数据。
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from datetime import datetime
from typing import Dict, List, Optional, Set

from .config import Config
from .http import HttpClient
from .models import Quote, normalize_code
from .sources.boards import BoardSource
from .sources.eastmoney_batch import EastmoneyBatchSource
from .sources.profile import CompanyProfile, ProfileSource
from .sources.search import SearchSource
from .storage import Storage

logger = logging.getLogger(__name__)


def quote_to_dict(quote: Quote) -> dict:
    """把行情转成前端用的扁平结构。"""
    return {
        "code": quote.code,
        "name": quote.name,
        "price": quote.price,
        "prev_close": quote.prev_close,
        "open": quote.open,
        "high": quote.high,
        "low": quote.low,
        "volume": quote.volume,
        "amount": quote.amount,
        "change": quote.change,
        "change_pct": quote.change_pct,
        "turnover": quote.turnover,
        "pe": quote.pe,
        "pb": quote.pb,
        "total_mv": quote.total_mv,
        "float_mv": quote.float_mv,
        "limit_up": quote.limit_up,
        "limit_down": quote.limit_down,
        "industry": quote.industry,
        "region": quote.region,
        "concepts": quote.concepts,
        "main_net_inflow": quote.main_net_inflow,
        "quote_time": quote.quote_time.isoformat(timespec="seconds")
        if quote.quote_time
        else None,
        "source": quote.source,
    }


class QuoteEngine:
    """后台轮询 + 内存缓存 + 广播。"""

    def __init__(self, config: Config) -> None:
        self.config = config
        self.storage = Storage(config.storage.path)
        self.client = HttpClient(
            timeout=config.sources.timeout,
            retries=config.sources.retries,
            min_interval=config.sources.min_interval,
        )
        self.source = EastmoneyBatchSource(self.client)
        self.profile_source = ProfileSource(self.client)
        self.board_source = BoardSource(self.client)
        self.search_source = SearchSource(self.client)

        self._quotes: Dict[str, Quote] = {}
        self._quotes_lock = threading.Lock()
        self._subscribers: Set[asyncio.Queue] = set()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self._last_poll_at: Optional[datetime] = None
        self._last_error = ""
        self._version = 0
        # 基本面按天缓存，避免每次加自选都打 F10
        self._profile_cache: Dict[str, tuple[float, dict]] = {}

    # ---------- 生命周期 ----------

    def start(self, loop: asyncio.AbstractEventLoop) -> None:
        """启动后台轮询线程。"""
        self._loop = loop
        self._running = True
        self._thread = threading.Thread(target=self._poll_loop, daemon=True, name="quote-engine")
        self._thread.start()
        logger.info("行情引擎已启动，轮询间隔 %s 秒", self.config.poll.interval_seconds)

    def stop(self) -> None:
        self._running = False
        if self._thread is not None:
            self._thread.join(timeout=5)
        self.client.session.close()
        self.storage.close()

    def _poll_loop(self) -> None:
        interval = max(1, self.config.poll.interval_seconds)
        while self._running:
            started = time.monotonic()
            try:
                self.poll_once()
            except Exception as exc:  # noqa: BLE001 —— 单轮失败不终止引擎
                self._last_error = str(exc)
                logger.exception("行情轮询异常: %s", exc)
            elapsed = time.monotonic() - started
            time.sleep(max(0.2, interval - elapsed))

    # ---------- 拉取 ----------

    def poll_once(self) -> Dict[str, Quote]:
        """执行一轮拉取并广播。"""
        codes = self.storage.watchlist_codes()
        if not codes:
            with self._quotes_lock:
                self._quotes.clear()
            self._version += 1
            self._broadcast({"type": "quotes", "version": self._version, "quotes": []})
            return {}

        quotes = self.source.fetch(codes)
        with self._quotes_lock:
            self._quotes.update(quotes)
            snapshot = dict(self._quotes)
        self._last_poll_at = datetime.now()
        self._last_error = ""
        self._version += 1
        self._broadcast(
            {
                "type": "quotes",
                "version": self._version,
                "polled_at": self._last_poll_at.isoformat(timespec="seconds"),
                "quotes": [quote_to_dict(q) for q in snapshot.values()],
            }
        )
        logger.info("轮询完成：%d/%d 只成功", len(quotes), len(codes))
        return snapshot

    def snapshot(self) -> dict:
        """当前缓存快照，供 HTTP 接口使用。"""
        with self._quotes_lock:
            quotes = [quote_to_dict(q) for q in self._quotes.values()]
        return {
            "version": self._version,
            "polled_at": self._last_poll_at.isoformat(timespec="seconds")
            if self._last_poll_at
            else None,
            "quotes": quotes,
            "error": self._last_error,
        }

    # ---------- 订阅 ----------

    def subscribe(self) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=16)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        self._subscribers.discard(queue)

    def _broadcast(self, message: dict) -> None:
        """从轮询线程向事件循环投递。线程安全。"""
        if self._loop is None:
            return
        try:
            self._loop.call_soon_threadsafe(self._dispatch, message)
        except RuntimeError:
            pass  # 事件循环已关闭

    def _dispatch(self, message: dict) -> None:
        """在事件循环线程内执行，把消息塞进每个订阅队列。"""
        for queue in list(self._subscribers):
            try:
                queue.put_nowait(message)
            except asyncio.QueueFull:
                # 客户端消费不过来，丢掉这一帧而不是阻塞引擎
                try:
                    queue.get_nowait()
                    queue.put_nowait(message)
                except (asyncio.QueueEmpty, asyncio.QueueFull):
                    pass

    # ---------- 自选股 ----------

    def add_code(self, code: str) -> dict:
        """加入自选股，并立刻拉取该股行情与资料。"""
        normalized = normalize_code(code)
        added = self.storage.add_to_watchlist(normalized)
        if added:
            logger.info("加入自选: %s", normalized)
            # 立刻补一份该股行情，避免等下一轮
            try:
                quotes = self.source.fetch([normalized])
                with self._quotes_lock:
                    self._quotes.update(quotes)
                if quotes:
                    self._version += 1
                    self._broadcast(
                        {
                            "type": "quotes",
                            "version": self._version,
                            "polled_at": datetime.now().isoformat(timespec="seconds"),
                            "quotes": [
                                quote_to_dict(q) for q in self._quotes.values()
                            ],
                        }
                    )
            except Exception as exc:  # noqa: BLE001
                logger.warning("新增自选首次拉取失败 %s: %s", normalized, exc)
        return {"code": normalized, "added": added}

    def remove_code(self, code: str) -> bool:
        normalized = normalize_code(code)
        removed = self.storage.remove_from_watchlist(normalized)
        if removed:
            with self._quotes_lock:
                self._quotes.pop(normalized, None)
            self._version += 1
            self._broadcast(
                {
                    "type": "quotes",
                    "version": self._version,
                    "polled_at": datetime.now().isoformat(timespec="seconds"),
                    "quotes": [quote_to_dict(q) for q in self._quotes.values()],
                }
            )
            logger.info("移出自选: %s", normalized)
        return removed

    def watchlist(self) -> List[dict]:
        return [
            {"code": row["code"], "name": row["name"] or "", "added_at": row["added_at"]}
            for row in self.storage.watchlist()
        ]

    # ---------- 参考资料 ----------

    def get_profile(self, code: str, max_age: float = 86400.0) -> Optional[dict]:
        """取个股基本面档案。优先内存缓存，其次 SQLite 缓存，最后才请求源站。"""
        normalized = normalize_code(code)

        now = time.monotonic()
        hit = self._profile_cache.get(normalized)
        if hit and now - hit[0] < max_age:
            return hit[1]

        cached = self.storage.load_profile(normalized, max_age_seconds=max_age)
        if cached:
            try:
                payload = json.loads(cached)
            except json.JSONDecodeError:
                payload = None
            if payload:
                self._profile_cache[normalized] = (now, payload)
                return payload

        profile = self.profile_source.fetch(normalized)
        if profile is None:
            return None
        payload = profile.to_dict()
        self._profile_cache[normalized] = (now, payload)
        try:
            self.storage.save_profile(normalized, json.dumps(payload, ensure_ascii=False))
        except Exception as exc:  # noqa: BLE001
            logger.warning("基本面缓存写入失败 %s: %s", normalized, exc)
        return payload

    def get_boards(self, code: str) -> dict:
        """取个股所属行业板块及行情。"""
        normalized = normalize_code(code)
        boards = self.board_source.boards_of(normalized)
        return boards.to_dict()

    def get_board_detail(self, board_code: str) -> Optional[dict]:
        detail = self.board_source.board_detail(board_code)
        if detail is None:
            return None
        return {
            "code": detail.code,
            "name": detail.name,
            "change_pct": detail.change_pct,
            "main_net_inflow": detail.main_net_inflow,
            "leader": detail.leader,
            "leader_change_pct": detail.leader_change_pct,
            "up_count": detail.up_count,
            "down_count": detail.down_count,
            "members": detail.members,
        }

    def industry_ranking(self, limit: int = 30) -> List[dict]:
        return self.board_source.industry_boards(limit)

    def search(self, keyword: str, limit: int = 10) -> List[dict]:
        return [hit.to_dict() for hit in self.search_source.search(keyword, limit)]
