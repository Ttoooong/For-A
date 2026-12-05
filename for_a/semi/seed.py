"""种子数据导入函数。"""

from __future__ import annotations

import json

from .storage import SemiStorage
from .taxonomy import (
    COMPANIES,
    COMPANY_INDICATORS,
    INDICATORS,
    SEGMENTS,
)


def seed(storage: SemiStorage) -> int:
    """将 taxonomy 种子数据导入存储。返回导入条目总数。"""
    count = 0
    for code, info in SEGMENTS.items():
        storage.conn.execute(
            "INSERT OR REPLACE INTO semi_segments (code, name, category, parent, description) "
            "VALUES (?, ?, ?, ?, ?)",
            (code, info["name"], info["category"], info.get("parent"), info.get("description")),
        )
        count += 1
    for code, info in INDICATORS.items():
        storage.conn.execute(
            "INSERT OR REPLACE INTO semi_indicators "
            "(code, name, unit, tier, segment_code, source, description, period_type) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                code, info["name"], info.get("unit", ""), info["tier"],
                info.get("segment_code"), info.get("source", ""),
                info.get("description", ""), info.get("period_type", "actual"),
            ),
        )
        count += 1
    for code, info in COMPANIES.items():
        storage.conn.execute(
            "INSERT OR REPLACE INTO semi_companies (code, name, market, segment_codes) "
            "VALUES (?, ?, ?, ?)",
            (code, info["name"], info["market"], json.dumps(info["segment_codes"], ensure_ascii=False)),
        )
        count += 1
    for link in COMPANY_INDICATORS:
        storage.conn.execute(
            "INSERT OR REPLACE INTO semi_company_indicators "
            "(company_code, indicator_code, linkage, sensitivity, rationale) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                link["company_code"], link["indicator_code"],
                link["linkage"], link.get("sensitivity", 0.5), link.get("rationale", ""),
            ),
        )
        count += 1
    storage.conn.commit()
    return count
