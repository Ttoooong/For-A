"""半导体看板 FastAPI 应用工厂。"""
from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from ..storage import SemiStorage
from .service import SemiWebService

_BASE_DIR = Path(__file__).parent
_STATIC_DIR = _BASE_DIR / "static"
_TEMPLATE_DIR = _BASE_DIR / "templates"


def create_semi_app(storage: SemiStorage) -> FastAPI:
    """创建半导体看板 FastAPI 应用。"""
    app = FastAPI(title="半导体产业情报看板")
    service = SemiWebService(storage)

    # 静态资源与模板
    _STATIC_DIR.mkdir(parents=True, exist_ok=True)
    _TEMPLATE_DIR.mkdir(parents=True, exist_ok=True)
    app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")
    templates = Jinja2Templates(directory=str(_TEMPLATE_DIR))

    # ---- HTML 页面路由 ----

    @app.get("/", response_class=HTMLResponse)
    def dashboard(request: Request) -> HTMLResponse:
        data = service.dashboard_data()
        return templates.TemplateResponse(
            request, "dashboard.html", {"request": request, **data}
        )

    @app.get("/price", response_class=HTMLResponse)
    def price(
        request: Request,
        variety: str = Query(default=""),
    ) -> HTMLResponse:
        data = service.price_data(variety)
        return templates.TemplateResponse(
            request, "price.html", {"request": request, **data}
        )

    @app.get("/chain", response_class=HTMLResponse)
    def chain(
        request: Request,
        segment: str = Query(default=""),
    ) -> HTMLResponse:
        data = service.chain_data(segment)
        return templates.TemplateResponse(
            request, "chain.html", {"request": request, **data}
        )

    @app.get("/alerts", response_class=HTMLResponse)
    def alerts(request: Request) -> HTMLResponse:
        data = service.alerts_data()
        return templates.TemplateResponse(
            request, "alerts.html", {"request": request, **data}
        )

    @app.get("/report", response_class=HTMLResponse)
    def report(
        request: Request,
        date: str = Query(default=""),
    ) -> HTMLResponse:
        data = service.report_data(date)
        return templates.TemplateResponse(
            request, "report.html", {"request": request, **data}
        )

    @app.get("/company/{code}", response_class=HTMLResponse)
    def company(request: Request, code: str) -> HTMLResponse:
        data = service.company_data(code)
        return templates.TemplateResponse(
            request, "company.html", {"request": request, **data}
        )

    # ---- JSON API 路由 ----

    @app.get("/api/observations/{indicator_code}")
    def api_observations(indicator_code: str) -> JSONResponse:
        obs = storage.observations(indicator_code, limit=50) or []
        return JSONResponse(obs)

    @app.get("/api/prices/{variety}")
    def api_prices(variety: str) -> JSONResponse:
        series = storage.price_series(variety, limit=50) or []
        return JSONResponse(series)

    @app.get("/api/sources")
    def api_sources() -> JSONResponse:
        status = storage.source_status() or []
        return JSONResponse(status)

    return app
