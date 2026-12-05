"""半导体产业情报看板。

对外只暴露一个入口 :func:`create_semi_app`，CLI 用它把 FastAPI 应用交给 uvicorn：

    from for_a.semi.web import create_semi_app
    uvicorn.run(create_semi_app(config), host="127.0.0.1", port=8848)
"""

from __future__ import annotations

from .app import create_semi_app

__all__ = ["create_semi_app"]
