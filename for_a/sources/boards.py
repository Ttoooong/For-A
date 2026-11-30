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
from typing import Dict, List, Optional

from ..http import HttpClient
from ..models import eastmoney_secid

logger = logging.getLogger(__name__)

SLIST_ENDPOINT = "/api/qt/slist/get"
CLIST_ENDPOINT = "/api/qt/clist/get"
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

    def __init__(self, client: HttpClient, hosts: tuple[str, ...] = HOSTS) -> None:
        self.client = client
        self.hosts = list(hosts)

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
                    change_pct=float(item.get("f3") or 0),
                    main_net_inflow=float(item.get("f62") or 0),
                    up_count=int(item.get("f104") or 0),
                    down_count=int(item.get("f105") or 0),
                )
            )
        return result

    def board_detail(self, board_code: str, limit: int = 20) -> Optional[Board]:
        """拉取单个板块的行情与成分股排名。"""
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
        try:
            payload = self._get_json(CLIST_ENDPOINT, params)
        except Exception as exc:  # noqa: BLE001
            logger.warning("板块详情查询失败 %s: %s", board_code, exc)
            return None

        data = payload.get("data") or {}
        members = data.get("diff") or []
        if not members:
            return None

        leader = members[0]
        return Board(
            code=board_code,
            name=str(data.get("name") or board_code),
            change_pct=float(leader.get("f3") or 0),
            main_net_inflow=float(members[0].get("f62") or 0),
            leader=str(leader.get("f14") or ""),
            leader_change_pct=float(leader.get("f3") or 0),
            up_count=int(data.get("f104") or 0),
            down_count=int(data.get("f105") or 0),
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

    def industry_boards(self, limit: int = 30) -> List[Dict[str, object]]:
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

        return [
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
