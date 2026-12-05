"""半导体产业情报看板的 FastAPI 应用。

设计原则与 CLI 一致：**数据要诚实**。看板只呈现库里有的东西，
拿不到的数据显式列出，序列太短就打上「数据积累中」的标记。

页面（服务端渲染，Jinja2 模板）：
* ``/``            市场趋势看板
* ``/price``       产品价格监控
* ``/chain``       产业链映射与公司档案
* ``/alerts``      异常变化预警与日报
* ``/report``      日报列表，``/report/{date}`` 日报详情
* ``/company/{code}`` 公司档案详情

JSON API 前缀 ``/api``，供页面上的少量交互（联动表过滤、刷新按钮）调用。
"""

from __future__ import annotations

import logging
import threading
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from ...config import Config
from ...http import HttpClient
from ..collector import SemiCollector
from ..report import SemiReportBuilder
from ..rules import SEMI_RULE_NAMES, build_semi_rule
from ..rules.base import SemiRuleContext
from ..seed import seed
from ..storage import SemiStorage
from .service import SemiWebService, markdown_to_html

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent
TEMPLATE_DIR = BASE_DIR / "templates"
STATIC_DIR = BASE_DIR / "static"


def _host_map(config: Config) -> Dict[str, List[str]]:
    """把配置里的主机候选整理成采集器要的字典。"""
    hosts = config.semi.hosts
    return {
        "push2": list(hosts.push2),
        "datacenter": list(hosts.datacenter),
        "trendforce": list(hosts.trendforce),
        "wsts": list(hosts.wsts),
        "ths": list(hosts.ths),
        "stats_gov": list(hosts.stats_gov),
    }


class _RefreshRunner:
    """后台采集调度器。

    采集一轮可能要几十秒，不能把 HTTP 请求挂住，所以丢到后台线程里跑。
    同时用一把锁防止并发触发多轮采集。
    """

    def __init__(self, config: Config) -> None:
        self.config = config
        self._lock = threading.Lock()
        self._running = False
        self.last_run_id: str = ""
        self.last_error: str = ""

    @property
    def running(self) -> bool:
        return self._running

    def start(self) -> Optional[str]:
        """启动一轮采集。已在跑时返回 ``None``。"""
        if not self._lock.acquire(blocking=False):
            return None
        self._running = True
        run_id = uuid.uuid4().hex[:12]
        self.last_run_id = run_id
        thread = threading.Thread(
            target=self._work, args=(run_id,), name="semi-refresh", daemon=True
        )
        thread.start()
        return run_id

    def _work(self, run_id: str) -> None:
        storage = SemiStorage(self.config.storage.path)
        client = HttpClient(timeout=20.0, min_interval=self.config.sources.min_interval)
        try:
            collector = SemiCollector(
                storage=storage,
                http=client,
                hosts=_host_map(self.config),
                codes=self.config.semi.codes,
                capture_dir=self.config.semi.capture_dir or None,
            )
            results = collector.run()
            ok = len([r for r in results.values() if r.ok])
            logger.info("后台采集 %s 完成：成功 %s / 共 %s", run_id, ok, len(results))
        except Exception as exc:  # noqa: BLE001 —— 后台线程崩了不该影响服务
            self.last_error = str(exc)
            logger.warning("后台采集 %s 失败: %s", run_id, exc)
        finally:
            try:
                storage.close()
            finally:
                self._running = False
                self._lock.release()


class _AppState:
    """应用级共享状态。

    FastAPI 的同步路由跑在线程池里，同一个 SQLite 连接可能被不同线程用到，
    所以这里用 ``check_same_thread=False`` 打开连接，再用一把锁把数据库访问串起来。
    """

    def __init__(self, config: Config) -> None:
        self.config = config
        self.lock = threading.RLock()
        self.storage = SemiStorage(config.storage.path, check_same_thread=False)
        seed(self.storage)
        self.service = SemiWebService(self.storage, lock=self.lock)
        self.refresher = _RefreshRunner(config)

    # ---------- 直接访问存储时的加锁辅助 ----------

    def reports(self, limit: int = 60) -> List[Any]:
        """日报列表。"""
        with self.lock:
            return list(self.storage.reports(limit=limit))

    def report(self, report_date: str) -> Optional[Any]:
        """某一天的日报。"""
        with self.lock:
            return self.storage.report(report_date)

    def indicator(self, code: str) -> Optional[Any]:
        """指标定义。"""
        with self.lock:
            return self.storage.indicator(code)


def create_semi_app(config: Config) -> FastAPI:
    """构造看板应用。这是本模块对外唯一必需的入口。"""
    state = _AppState(config)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        try:
            state.storage.close()
        except Exception as exc:  # noqa: BLE001 —— 关闭失败不影响退出
            logger.warning("关闭数据库连接失败: %s", exc)

    app = FastAPI(
        title="for-a 半导体产业情报看板",
        description="产业链、价格、传导映射与研究日报",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.semi = state

    app.mount(
        "/static",
        StaticFiles(directory=str(STATIC_DIR)),
        name="static",
    )
    templates = Jinja2Templates(directory=str(TEMPLATE_DIR))
    templates.env.globals["tier_label"] = _tier_label
    templates.env.globals["min_series_length"] = 3

    # ---------- 页面 ----------

    def render(
        request: Request,
        template: str,
        active: str,
        context: Optional[Dict[str, Any]] = None,
    ) -> HTMLResponse:
        payload: Dict[str, Any] = {
            "active": active,
            "sources": state.service.source_health(),
            "overview": state.service.overview(),
            "nav_items": NAV_ITEMS,
        }
        if context:
            payload.update(context)
        return templates.TemplateResponse(
            request=request, name=template, context=payload
        )

    @app.get("/", response_class=HTMLResponse)
    def page_dashboard(request: Request) -> HTMLResponse:
        service = state.service
        indicators = service.indicators()
        actual = [i for i in indicators if i["tier"] != "unavailable"]
        return render(
            request,
            "dashboard.html",
            "dashboard",
            {
                "cross_segment": [i for i in actual if not i["code"].startswith("price.")],
                "sector_rows": service.sectors(),
                "official_rows": [
                    i for i in actual if i["tier"] == "official"
                ],
                "forecasts": service.forecasts(),
                "news": service.news(limit=10),
                "unavailable": service.unavailable_indicators(),
                "board_metrics": service.board_metrics(),
            },
        )

    @app.get("/price", response_class=HTMLResponse)
    def page_price(request: Request) -> HTMLResponse:
        service = state.service
        indicators = service.indicators()
        price_indicators = [i for i in indicators if i["code"].startswith("price.")]
        linkage_indicators = [
            i
            for i in indicators
            if i["code"].startswith("price.")
            and i["tier"] != "unavailable"
            and i["has_value"]
        ]
        return render(
            request,
            "price.html",
            "price",
            {
                "prices": service.prices(),
                "price_indicators": price_indicators,
                "linkage_indicators": linkage_indicators,
                "unavailable": service.unavailable_indicators(),
                "news": service.news(limit=8),
            },
        )

    @app.get("/chain", response_class=HTMLResponse)
    def page_chain(request: Request) -> HTMLResponse:
        service = state.service
        segment = request.query_params.get("segment") or ""
        selected: Optional[dict] = None
        segment_indicators: List[dict] = []
        segment_companies: List[dict] = []
        if segment:
            rows = service.segment_list()
            for row in rows:
                if row["code"] == segment:
                    selected = {
                        "code": row["code"],
                        "name": row["name"],
                        "level": row["level"],
                        "parent_code": row["parent_code"] or "",
                        "description": row["description"],
                    }
                    break
            segment_indicators = [
                item
                for item in service.indicators()
                if item["segment_code"] == segment
            ]
            segment_companies = service.companies(segment)
        return render(
            request,
            "chain.html",
            "chain",
            {
                "tree": service.segments(),
                "selected": selected,
                "segment_indicators": segment_indicators,
                "segment_companies": segment_companies,
                "all_companies": service.companies(),
                "unavailable": service.unavailable_indicators(),
            },
        )

    @app.get("/company/{code}", response_class=HTMLResponse)
    def page_company(request: Request, code: str) -> HTMLResponse:
        profile = state.service.company(code)
        if profile is None:
            raise HTTPException(status_code=404, detail=f"未找到公司 {code}")
        return render(
            request,
            "company.html",
            "chain",
            {
                "company": profile,
                "unavailable": state.service.unavailable_indicators(),
            },
        )

    @app.get("/alerts", response_class=HTMLResponse)
    def page_alerts(request: Request) -> HTMLResponse:
        service = state.service
        return render(
            request,
            "alerts.html",
            "alerts",
            {
                "alerts": service.recent_alerts(),
                "runs": service.runs(limit=10),
                "reports": state.reports(limit=10),
                "unavailable": service.unavailable_indicators(),
            },
        )

    @app.get("/report", response_class=HTMLResponse)
    def page_reports(request: Request) -> HTMLResponse:
        return render(
            request,
            "report.html",
            "alerts",
            {"reports": state.reports(limit=60)},
        )

    @app.get("/report/{report_date}", response_class=HTMLResponse)
    def page_report_detail(request: Request, report_date: str) -> HTMLResponse:
        row = state.report(report_date)
        if row is None:
            raise HTTPException(
                status_code=404, detail=f"未找到 {report_date} 的日报"
            )
        return render(
            request,
            "report.html",
            "alerts",
            {
                "reports": state.reports(limit=60),
                "current_report": {
                    "report_date": row["report_date"],
                    "markdown": row["markdown"],
                    "html": markdown_to_html(row["markdown"]),
                    "generated_at": row["generated_at"],
                },
            },
        )

    # ---------- JSON API ----------

    @app.get("/api/segments")
    def api_segments() -> Dict[str, Any]:
        return {"segments": state.service.segments()}

    @app.get("/api/indicators")
    def api_indicators() -> Dict[str, Any]:
        return {"indicators": state.service.indicators()}

    @app.get("/api/observations/{code}")
    def api_observations(code: str) -> Dict[str, Any]:
        payload = state.service.observations(code)
        if payload is None:
            raise HTTPException(status_code=404, detail=f"未找到指标 {code}")
        return payload

    @app.get("/api/prices")
    def api_prices() -> Dict[str, Any]:
        return {"prices": state.service.prices()}

    @app.get("/api/prices/linkage")
    def api_price_linkage(
        indicator: str = Query(..., description="指标码"),
    ) -> Dict[str, Any]:
        indicator_row = state.indicator(indicator)
        if indicator_row is None:
            raise HTTPException(status_code=404, detail=f"未找到指标 {indicator}")
        return {
            "indicator": indicator,
            "indicator_name": indicator_row["name"],
            "tier": indicator_row["tier"],
            "tier_label": _tier_label(indicator_row["tier"]),
            "source_url": indicator_row["source_url"],
            "linkage": state.service.price_linkage(indicator),
        }

    @app.get("/api/sectors")
    def api_sectors() -> Dict[str, Any]:
        return {
            "sectors": state.service.sectors(),
            "board_metrics": state.service.board_metrics(),
        }

    @app.get("/api/companies")
    def api_companies(segment: Optional[str] = Query(None)) -> Dict[str, Any]:
        return {"companies": state.service.companies(segment)}

    @app.get("/api/companies/{code}")
    def api_company(code: str) -> Dict[str, Any]:
        profile = state.service.company(code)
        if profile is None:
            raise HTTPException(status_code=404, detail=f"未找到公司 {code}")
        return profile

    @app.get("/api/news")
    def api_news(
        limit: int = Query(50, ge=1, le=500),
        tag: Optional[str] = Query(None),
    ) -> Dict[str, Any]:
        return {"news": state.service.news(limit=limit, tag=tag)}

    @app.get("/api/alerts")
    def api_alerts() -> Dict[str, Any]:
        return {
            "alerts": state.service.recent_alerts(),
            "rules": list(SEMI_RULE_NAMES),
        }

    @app.get("/api/reports")
    def api_reports() -> Dict[str, Any]:
        rows = state.reports(limit=60)
        return {
            "reports": [
                {
                    "report_date": row["report_date"],
                    "generated_at": row["generated_at"],
                }
                for row in rows
            ]
        }

    @app.get("/api/reports/{report_date}")
    def api_report(report_date: str) -> Dict[str, Any]:
        row = state.report(report_date)
        if row is None:
            raise HTTPException(
                status_code=404, detail=f"未找到 {report_date} 的日报"
            )
        return {
            "report_date": row["report_date"],
            "markdown": row["markdown"],
            "generated_at": row["generated_at"],
        }

    @app.get("/api/health")
    def api_health() -> Dict[str, Any]:
        return {
            "sources": state.service.source_health(),
            "refresh_running": state.refresher.running,
            "last_run_id": state.refresher.last_run_id,
        }

    @app.post("/api/refresh")
    def api_refresh() -> JSONResponse:
        run_id = state.refresher.start()
        if run_id is None:
            return JSONResponse(
                status_code=409,
                content={
                    "started": False,
                    "run_id": state.refresher.last_run_id,
                    "message": "已有采集在运行中",
                },
            )
        return JSONResponse(
            content={"started": True, "run_id": run_id, "message": "采集已在后台启动"}
        )

    @app.post("/api/report/generate")
    def api_report_generate(report_date: Optional[str] = Query(None)) -> Dict[str, Any]:
        with state.lock:
            builder = SemiReportBuilder(state.storage)
            report = builder.build(report_date)
            state.storage.save_report(report)
        return {"report_date": report.report_date, "saved": True}

    return app


#: 顶部导航项。
NAV_ITEMS = [
    {"key": "dashboard", "label": "市场趋势看板", "href": "/"},
    {"key": "price", "label": "产品价格监控", "href": "/price"},
    {"key": "chain", "label": "产业链映射与公司档案", "href": "/chain"},
    {"key": "alerts", "label": "异常变化预警与日报", "href": "/alerts"},
]


def _tier_label(tier: str) -> str:
    """来源层级的中文名。与日报共用同一份定义。"""
    from ..report import TIER_LABELS

    return TIER_LABELS.get(tier, tier)
