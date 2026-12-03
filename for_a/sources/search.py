"""选股搜索源。

用户输入代码、名称或拼音首字母，这里返回候选标的。

腾讯 ``smartbox`` 是首选：一次请求即可覆盖代码 / 中文名 / 拼音三种输入
（``zgpa`` -> 中国平安），中文以 ``\\uXXXX`` 转义形式返回，与报文编码无关。
新浪 ``suggest`` 作为备选，名称在第 5 个字段而非第 1 个。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import List

from ..http import HttpClient
from ..models import SymbolError, normalize_code

logger = logging.getLogger(__name__)

TENCENT_ENDPOINT = "https://smartbox.gtimg.cn/s3/"
SINA_ENDPOINT = "https://suggest3.sinajs.cn/suggest/type=11,12,13,14,15&key={kw}"

# 腾讯返回： market~code~name~pinyin~type ，多个候选以 ^ 分隔
_TENCENT_RE = re.compile(
    r"(?P<market>sh|sz|bj|hk|us)\~(?P<code>[a-zA-Z0-9.]+)\~"
    r"(?P<name>[^\^]*)\~(?P<pinyin>[^\^]*)\~(?P<type>[^\^]*)"
)

# 腾讯把中文转义成 \uXXXX，需要还原
_UNICODE_ESCAPE_RE = re.compile(r"\\u([0-9a-fA-F]{4})")

# 只保留 A 股，过滤港美股与退市整理股
_KEEP_TYPES = {"GP-A"}


def _decode_escapes(text: str) -> str:
    """还原 ``\\uXXXX`` 转义。"""
    return _UNICODE_ESCAPE_RE.sub(lambda m: chr(int(m.group(1), 16)), text)


@dataclass
class SearchHit:
    """一条搜索结果。"""

    code: str  # 600519.SH
    name: str
    market: str
    source: str = "tencent"

    def to_dict(self) -> dict:
        return {"code": self.code, "name": self.name, "market": self.market}


class SearchSource:
    """按代码 / 名称 / 拼音搜索标的。"""

    name = "search"

    def __init__(self, client: HttpClient) -> None:
        self.client = client

    def search(self, keyword: str, limit: int = 10) -> List[SearchHit]:
        keyword = keyword.strip()
        if not keyword:
            return []
        hits = self._search_tencent(keyword)
        if not hits:
            hits = self._search_sina(keyword)
        return hits[:limit]

    def _search_tencent(self, keyword: str) -> List[SearchHit]:
        try:
            resp = self.client.get(TENCENT_ENDPOINT, params={"q": keyword, "t": "all"})
        except Exception as exc:  # noqa: BLE001
            logger.warning("腾讯选股搜索失败 %s: %s", keyword, exc)
            return []
        # 报文为 ASCII + \uXXXX 转义，用 latin-1 拿原始字符再还原转义
        return self._parse_tencent(resp.content.decode("latin-1"))

    @staticmethod
    def _parse_tencent(text: str) -> List[SearchHit]:
        hits: List[SearchHit] = []
        seen = set()
        for match in _TENCENT_RE.finditer(text):
            market = match.group("market").upper()
            if market not in ("SH", "SZ", "BJ"):
                continue
            if match.group("type") not in _KEEP_TYPES:
                continue
            digits = match.group("code")
            if not digits.isdigit() or len(digits) != 6:
                continue
            code = f"{digits}.{market}"
            if code in seen:
                continue
            seen.add(code)
            hits.append(
                SearchHit(
                    code=code,
                    name=_decode_escapes(match.group("name")),
                    market=market,
                )
            )
        return hits

    def _search_sina(self, keyword: str) -> List[SearchHit]:
        try:
            resp = self.client.get(
                SINA_ENDPOINT.format(kw=keyword),
                headers={"Referer": "https://finance.sina.com.cn"},
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("新浪选股搜索失败 %s: %s", keyword, exc)
            return []
        resp.encoding = "gbk"
        return self._parse_sina(resp.text)

    @staticmethod
    def _parse_sina(text: str) -> List[SearchHit]:
        hits: List[SearchHit] = []
        # 格式： var suggestvalue="代码,类型,代码,带前缀代码,名称,..."
        for chunk in text.split('"')[1].split(";"):
            parts = chunk.split(",")
            if len(parts) < 5:
                continue
            raw_code, name = parts[3], parts[4]
            if not raw_code or not name:
                continue
            try:
                code = normalize_code(raw_code)
            except SymbolError:
                continue
            if not code.endswith((".SH", ".SZ", ".BJ")):
                continue
            hits.append(
                SearchHit(
                    code=code,
                    name=name,
                    market=code.rpartition(".")[2],
                    source="sina",
                )
            )
        return hits
