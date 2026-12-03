"""行业板块源（东方财富）。

回答两个问题：

1. **这只股票属于哪些板块？** —— ``slist/get`` 直接返回该股所属的全部板块及其代码。
   实测贵州茅台命中 32 个板块，其中"白酒Ⅱ"=BK1277、"食品饮料"=BK0438。
2. **这个板块现在怎么样？** —— ``clist/get`` 拉板块行情与成分股排名。

板块代码（BKxxxx）是东财的内部编号，与行情里的行业名（f100，如"白酒Ⅱ"）
不是同一套标识，二者必须通过 ``slist`` 转换，不能靠名字匹配。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import List, Optional

from ..http import HttpClient
from ..models import eastmoney_secid

logger = logging.getLogger(__name__)


def _to_float(value: object) -> float:
    """板块接口的数值字段可能返回 ``-``，此时按 0 处理。"""
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0


def _to_int(value: object) -> int:
    try:
        return int(float(value))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0

SLIST_ENDPOINT = "/api/qt/slist/get"
CLIST_ENDPOINT = "/api/qt/clist/get"
STOCK_ENDPOINT = "/api/qt/stock/get"
REFERER = "https://quote.eastmoney.com/"

HOSTS = (
    "https://push2.eastmoney.com",
    "https://push2delay.eastmoney.com",
    "https://82.push2.eastmoney.com",
)


@dataclass
class Board:
    """一个板块。"""

    code: str  # BK1277
    name: str  # 白酒Ⅱ
    change_pct: float = 0.0
    main_net_inflow: float = 0.0
    leader: str = ""  # 领涨股
    leader_change_pct: float = 0.0
    up_count: int = 0
    down_count: int = 0
    members: List[dict] = field(default_factory=list)


@dataclass
class StockBoards:
    """某只股票所属的板块集合。"""

    code: str
    boards: List[Board] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "boards": [
                {
                    "code": b.code,
                    "name": b.name,
                    "change_pct": b.change_pct,
                    "main_net_inflow": b.main_net_inflow,
                    "leader": b.leader,
                    "leader_change_pct": b.leader_change_pct,
                    "up_count": b.up_count,
                    "down_count": b.down_count,
                }
                for b in self.boards
            ],
        }


class BoardSource:
    """板块与成分股数据源。"""

    name = "boards"

    def __init__(self, client: HttpClient, hosts: tuple = HOSTS) -> None:
        self.client = client
        self.hosts = list(hosts)
        # 板块代码 -> 名称。行情接口拿不到名称时从这里兜底
        self._name_cache: dict = {}

    def _get_json(self, path: str, params: dict) -> dict:
        last_error: Optional[Exception] = None
        for host in self.hosts:
            try:
                payload = self.client.get_json(
                    f"{host}{path}", params=params, headers={"Referer": REFERER}
                )
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                continue
            if payload.get("data"):
                return payload
            last_error = RuntimeError(f"{host} 返回空 data")
        raise RuntimeError(f"所有镜像均失败: {last_error}")

    def _get_json_quiet(self, path: str, params: dict) -> dict:
        """拿不到就返回空字典，不抛异常。用于"锦上添花"的附加信息。"""
        try:
            return self._get_json(path, params)
        except Exception as exc:  # noqa: BLE001
            logger.debug("可选数据获取失败 %s: %s", path, exc)
            return {}

    def boards_of(self, code: str) -> StockBoards:
        """返回某只股票所属的板块列表。"""
        result = StockBoards(code=code)
        params = {
            "spt": 3,
            "secid": eastmoney_secid(code),
            "pn": 1,
            "pz": 40,
            "po": 1,
            "np": 1,
            "fltt": 2,
            "invt": 2,
            "fields": "f12,f13,f14,f3,f62,f104,f105,f128,f140,f141",
        }
        try:
            payload = self._get_json(SLIST_ENDPOINT, params)
        except Exception as exc:  # noqa: BLE001
            logger.warning("板块归属查询失败 %s: %s", code, exc)
            return result

        for item in (payload.get("data") or {}).get("diff", []):
            board_code = str(item.get("f12") or "")
            if not board_code.startswith("BK"):
                continue
            result.boards.append(
                Board(
                    code=board_code,
                    name=str(item.get("f14") or ""),
                    change_pct=_to_float(item.get("f3")),
                    main_net_inflow=_to_float(item.get("f62")),
                    up_count=_to_int(item.get("f104")),
                    down_count=_to_int(item.get("f105")),
                )
            )
        return result

    def board_quote(self, board_code: str) -> Optional[dict]:
        """板块自身的行情。板块在东财内部也是一支"股票"，secid 前缀是 90。"""
        params = {
            "secid": f"90.{board_code}",
            "fltt": 2,
            "invt": 2,
            "fields": "f57,f58,f62,f86,f170",
        }
        payload = self._get_json_quiet(STOCK_ENDPOINT, params)
        data = payload.get("data") or {}
        if not data:
            return None
        return {
            "code": str(data.get("f57") or board_code),
            "name": str(data.get("f58") or board_code),
            "change_pct": _to_float(data.get("f170")),
            "main_net_inflow": _to_float(data.get("f62")),
            "quote_time": data.get("f86"),
        }

    def _board_name(self, board_code: str) -> str:
        """查板块名。优先用行情接口，其次用板块列表缓存。"""
        cached = self._name_cache.get(board_code)
        if cached:
            return cached
        for item in self.industry_boards(limit=500):
            if item.get("code"):
                self._name_cache[item["code"]] = item.get("name") or ""
        return self._name_cache.get(board_code, board_code)

    def board_detail(self, board_code: str, limit: int = 20) -> Optional[Board]:
        """拉取单个板块的行情与成分股排名。"""
        quote = self.board_quote(board_code) or {}

        params = {
            "pn": 1,
            "pz": limit,
            "po": 1,
            "np": 1,
            "fltt": 2,
            "invt": 2,
            "fid": "f3",
            "fs": f"b:{board_code}",
            "fields": "f12,f13,f14,f2,f3,f62",
        }
        payload = self._get_json_quiet(CLIST_ENDPOINT, params)
        data = payload.get("data") or {}
        members = data.get("diff") or []
        if not members:
            return None

        leader = members[0]
        return Board(
            code=board_code,
            name=quote.get("name") or self._board_name(board_code),
            change_pct=quote.get("change_pct") or _to_float(leader.get("f3")),
            main_net_inflow=quote.get("main_net_inflow") or _to_float(leader.get("f62")),
            leader=str(leader.get("f14") or ""),
            leader_change_pct=_to_float(leader.get("f3")),
            up_count=_to_int(data.get("f104")),
            down_count=_to_int(data.get("f105")),
            members=[
                {
                    "code": str(m.get("f12") or ""),
                    "name": str(m.get("f14") or ""),
                    "price": m.get("f2"),
                    "change_pct": m.get("f3"),
                }
                for m in members
            ],
        )

    def industry_boards(self, limit: int = 30) -> List[dict]:
        """行业板块涨跌幅排行。"""
        params = {
            "pn": 1,
            "pz": limit,
            "po": 1,
            "np": 1,
            "fltt": 2,
            "invt": 2,
            "fid": "f3",
            "fs": "m:90 t:2",
            "fields": "f12,f14,f3,f62,f104,f105,f128,f140",
        }
        try:
            payload = self._get_json(CLIST_ENDPOINT, params)
        except Exception as exc:  # noqa: BLE001
            logger.warning("行业板块排行失败: %s", exc)
            return []

        items = [
            {
                "code": str(item.get("f12") or ""),
                "name": str(item.get("f14") or ""),
                "change_pct": item.get("f3"),
                "main_net_inflow": item.get("f62"),
                "up_count": item.get("f104"),
                "down_count": item.get("f105"),
            }
            for item in (payload.get("data") or {}).get("diff", [])
        ]
        for item in items:
            if item["code"]:
                self._name_cache[item["code"]] = item["name"]
        return items
