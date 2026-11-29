"""Bangumi 只读客户端（legacy 关键词搜索 + v0 详情/关联条目）。

§3.25 实测：v0 POST /v0/search/subjects 的 keywords 当前被忽略（疑似 ES
降级），关键词搜索走 legacy GET /search/subject/{kw}（已弃用但可用）；
条目名含 HTML 实体（&quot; 等），出客户端前统一 html.unescape。
"""

from __future__ import annotations

import html
import urllib.parse

from .transport import DEFAULT_UA, Transport

BG_BASE = "https://api.bgm.tv"


class BangumiClient:
    def __init__(self, transport: Transport | None = None, *, ua: str = DEFAULT_UA,
                 base: str = BG_BASE) -> None:
        self.transport = transport or Transport(ua=ua)
        self.base = base.rstrip("/")

    def search_subject(self, keywords: str, type_: int | None = None,
                       max_results: int = 25) -> list[dict]:
        url = (f"{self.base}/search/subject/{urllib.parse.quote(keywords)}"
               f"?max_results={max_results}")
        if type_:
            url += f"&type={type_}"
        data = self.transport.request_json("GET", url)
        rows: list[dict] = []
        for subject in data.get("list", []) or []:
            rows.append({
                "id": subject.get("id"),
                "type": subject.get("type"),
                "name": html.unescape(subject.get("name") or ""),
                "name_cn": html.unescape(subject.get("name_cn") or ""),
                "date": subject.get("air_date") or "",
            })
        return rows

    def get_subject(self, subject_id) -> dict:
        data = self.transport.request_json("GET", f"{self.base}/v0/subjects/{subject_id}")
        infobox = data.get("infobox") or []
        return {
            "id": data.get("id"),
            "name": html.unescape(data.get("name") or ""),
            "name_cn": html.unescape(data.get("name_cn") or ""),
            "date": data.get("date") or "",
            "label": _infobox_value(infobox, ("厂牌",)),
            "catalog_number": _infobox_value(infobox, ("商品编号", "品番")),
            "infobox": infobox,
        }

    def get_related(self, subject_id) -> list[dict]:
        data = self.transport.request_json(
            "GET", f"{self.base}/v0/subjects/{subject_id}/subjects")
        rows: list[dict] = []
        for rel in (data if isinstance(data, list) else []):
            rows.append({
                "id": rel.get("id"),
                "type": rel.get("type"),
                "name": html.unescape(rel.get("name") or ""),
                "relation": html.unescape(rel.get("relation") or ""),
            })
        return rows


def _infobox_value(infobox: list, keys: tuple[str, ...]) -> str:
    for item in infobox:
        if item.get("key") in keys:
            value = item.get("value")
            if isinstance(value, list):
                value = "、".join(str(v) for v in value)
            return str(value or "").strip()
    return ""
