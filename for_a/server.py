"""Web 服务层。

对外提供：

* ``GET  /``                  前端页面
* ``WS   /ws``                实时行情推送（订阅即持续收到最新快照）
* ``GET  /api/quotes``        当前行情快照（轮询兜底用）
* ``GET  /api/watchlist``     自选股列表
* ``POST /api/watchlist``     加入自选
* ``DELETE /api/watchlist/{code}`` 移出自选
* ``GET  /api/search``        选股搜索
* ``GET  /api/stock/{code}``  个股详情：基本面 + 板块 + 公告
* ``GET  /api/stock/{code}/announcements``  该股公告
* ``GET  /api/boards``        行业板块排行
* ``GET  /api/board/{code}``  板块详情与成分股
"""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .config import Config
from .engine import QuoteEngine
from .models import normalize_code
from .sources.cninfo import CninfoSource

logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).parent / "static"


class WatchAdd(BaseModel):
    code: str


def create_app(config: Config) -> FastAPI:
    """构造 FastAPI 应用。"""
    engine = QuoteEngine(config)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        engine.start(asyncio.get_running_loop())
        try:
            yield
        finally:
            engine.stop()

    app = FastAPI(title="For-A", description="A 股信息监控平台", lifespan=lifespan)

    # ---------- 页面 ----------

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/favicon.ico")
    async def favicon() -> FileResponse:
        # 页面用的是内联 data URI，这里只是为了不产生 404 噪音
        return FileResponse(STATIC_DIR / "favicon.svg", media_type="image/svg+xml")

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    # ---------- WebSocket ----------

    @app.websocket("/ws")
    async def websocket_endpoint(ws: WebSocket) -> None:
        await ws.accept()
        queue = engine.subscribe()
        try:
            # 连上先推一份当前快照，前端不必等第一个轮询周期
            await ws.send_text(json.dumps(engine.snapshot(), ensure_ascii=False))
            while True:
                message = await queue.get()
                await ws.send_text(json.dumps(message, ensure_ascii=False))
        except WebSocketDisconnect:
            pass
        except Exception as exc:  # noqa: BLE001
            logger.warning("WebSocket 异常: %s", exc)
        finally:
            engine.unsubscribe(queue)

    # ---------- 行情 ----------

    @app.get("/api/quotes")
    async def quotes() -> dict:
        return engine.snapshot()

    # ---------- 自选股 ----------

    @app.get("/api/watchlist")
    async def watchlist() -> dict:
        return {"items": engine.watchlist()}

    @app.post("/api/watchlist")
    async def watchlist_add(payload: WatchAdd) -> dict:
        try:
            return engine.add_code(payload.code)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/watchlist/{code}")
    async def watchlist_remove(code: str) -> dict:
        if not engine.remove_code(code):
            raise HTTPException(status_code=404, detail="不在自选列表中")
        return {"code": code, "removed": True}

    # ---------- 选股 ----------

    @app.get("/api/search")
    async def search(
        q: str = Query(..., min_length=1), limit: int = Query(10, ge=1, le=30)
    ) -> dict:
        return {"items": await asyncio.to_thread(engine.search, q, limit)}

    # ---------- 个股详情 ----------

    @app.get("/api/stock/{code}")
    async def stock_detail(code: str) -> dict:
        normalized = _normalize(code)
        profile = await asyncio.to_thread(engine.get_profile, normalized)
        boards = await asyncio.to_thread(engine.get_boards, normalized)
        announcements = await asyncio.to_thread(_announcements, engine, normalized)
        return {
            "code": normalized,
            "profile": profile,
            "boards": boards.get("boards", []),
            "announcements": announcements,
        }

    @app.get("/api/stock/{code}/announcements")
    async def stock_announcements(
        code: str, limit: int = Query(10, ge=1, le=50)
    ) -> dict:
        normalized = _normalize(code)
        items = await asyncio.to_thread(_announcements, engine, normalized, limit)
        return {"code": normalized, "items": items}

    # ---------- 板块 ----------

    @app.get("/api/boards")
    async def boards(limit: int = Query(30, ge=1, le=100)) -> dict:
        items = await asyncio.to_thread(engine.industry_ranking, limit)
        return {"items": items}

    @app.get("/api/board/{board_code}")
    async def board_detail(board_code: str) -> dict:
        detail = await asyncio.to_thread(engine.get_board_detail, board_code)
        if detail is None:
            raise HTTPException(status_code=404, detail="板块不存在")
        return detail

    @app.get("/api/health")
    async def health() -> dict:
        return {"status": "ok", "version": engine._version}

    return app


def _normalize(code: str) -> str:
    try:
        return normalize_code(code)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _announcements(engine: QuoteEngine, code: str, limit: int = 10) -> list:
    """按股票代码拉公告。巨潮接口较慢，失败返回空列表而非报错。"""
    try:
        source = CninfoSource(engine.client)
        mapping = source.fetch([code], page_size=limit)
        return [
            {
                "title": a.title,
                "publish_time": a.publish_time.isoformat(timespec="seconds"),
                "url": a.url,
                "pdf_url": a.pdf_url,
            }
            for a in mapping.get(code, [])
        ]
    except Exception as exc:  # noqa: BLE001
        logger.warning("公告拉取失败 %s: %s", code, exc)
        return []


def serve(config: Config, host: str = "127.0.0.1", port: int = 8770) -> None:
    """启动服务。"""
    import uvicorn

    uvicorn.run(create_app(config), host=host, port=port, log_level="info")
