"""把种子数据导入数据库。

产业链环节、指标定义与公司映射是人工整理的产业事实，不是采集结果。
在首次采集前先落库，界面才有可展示的骨架。
"""

from __future__ import annotations

import logging

from .storage import SemiStorage
from .taxonomy import COMPANY_INDICATORS, COMPANIES, INDICATORS, SEGMENTS

logger = logging.getLogger(__name__)


def seed(storage: SemiStorage) -> None:
    """写入产业链环节、指标定义、公司与映射关系。幂等，可反复调用。"""
    storage.save_segments(SEGMENTS)
    storage.save_indicators(INDICATORS)
    storage.save_companies(COMPANIES)
    storage.save_company_links(COMPANY_INDICATORS)
    logger.info(
        "种子数据已写入：%s 个环节 / %s 个指标 / %s 家公司 / %s 条映射",
        len(SEGMENTS), len(INDICATORS), len(COMPANIES), len(COMPANY_INDICATORS),
    )
