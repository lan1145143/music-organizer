"""MusicBrainz 只读客户端（发行搜索/详情）。

无标签专辑的发行证据来源（§3.25 实测）：release 搜索 → 详情取
艺人/厂牌/目录编号/条码/曲表。只读事实容器，绝不写音频标签。
"""

from __future__ import annotations

import urllib.parse

from .transport import DEFAULT_UA, Transport

MB_WS = "https://musicbrainz.org/ws/2"


class MusicBrainzClient:
    def __init__(self, transport: Transport | None = None, *, ua: str = DEFAULT_UA,
                 base: str = MB_WS) -> None:
        self.transport = transport or Transport(ua=ua)
        self.base = base.rstrip("/")

    def search_release(self, query: str, limit: int = 25) -> list[dict]:
        url = f"{self.base}/release?query={urllib.parse.quote(query)}&fmt=json&limit={limit}"
        data = self.transport.request_json("GET", url)
        rows: list[dict] = []
        for rel in data.get("releases", []) or []:
            rows.append({
                "id": rel.get("id") or "",
                "title": rel.get("title") or "",
                "score": int(rel.get("score") or 0),
                "date": rel.get("date") or "",
                "country": rel.get("country") or "",
                "status": rel.get("status") or "",
                "artist": _credit_names(rel.get("artist-credit")),
            })
        return rows

    def get_release(self, mbid: str) -> dict:
        url = (f"{self.base}/release/{urllib.parse.quote(mbid)}"
               "?inc=artist-credits+labels&fmt=json")
        data = self.transport.request_json("GET", url)
        titles: list[str] = []
        for medium in data.get("media", []) or []:
            for track in medium.get("tracks", []) or []:
                title = (track.get("title") or "").strip()
                if title:
                    titles.append(title)
        label = catalog = ""
        for info in data.get("label-info") or []:
            if not label and isinstance(info.get("label"), dict):
                label = (info["label"].get("name") or "").strip()
            if not catalog:
                catalog = (info.get("catalog-number") or "").strip()
        return {
            "id": data.get("id") or mbid,
            "title": data.get("title") or "",
            "date": data.get("date") or "",
            "country": data.get("country") or "",
            "status": data.get("status") or "",
            "barcode": (data.get("barcode") or "").strip(),
            "artist": _credit_names(data.get("artist-credit")),
            "label": label,
            "catalog_number": catalog,
            "track_titles": titles,
        }


def _credit_names(credits) -> str:
    """artist-credit → 展示串（多艺人 "/" 连接；dict 与纯串条目都兼容）。"""
    names: list[str] = []
    for credit in credits or []:
        if isinstance(credit, dict):
            name = credit.get("name") or (credit.get("artist") or {}).get("name") or ""
        else:
            name = str(credit)
        if name and name not in names:
            names.append(name)
    return "/".join(names)
