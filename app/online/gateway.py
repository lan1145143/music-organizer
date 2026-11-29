"""联网识别网关：缓存优先、限流传输、只读证据产出。

策略（Phase 4A spike §3.25 实测，报告已归档 work/archive/Agent交接.md）：
- 发行证据 = MusicBrainz：搜索 → 按 score 逐个取详情 → 曲表覆盖率择优；
- 作品证据 = Bangumi：legacy 搜音乐条目 → 归一化匹配 → 反向关联取游戏锚点
  （实测音乐条目的关联列表单跳即含游戏，无需二级遍历）；
- 证据只进 Unit.online_evidence / messages，绝不写音频标签、不参与移动决策；
- negative 缓存防止对同一专辑反复打 API；传输失败不缓存（下次重试）。
"""

from __future__ import annotations

import difflib
import re
import time
import unicodedata

from .transport import OnlineDisabled, TransportError

# 归一化时剔除的分隔符/装饰符号（含全半角与 CJK 标点）
_STRIP = r"[・·、。,.:：;；!！?？「」『』()（）\[\]【】\-—～~'’\"“”]"


def normalize_name(text: str) -> str:
    """曲目/专辑名归一：NFKC + casefold + 去空白与标点。"""
    s = unicodedata.normalize("NFKC", text or "").casefold()
    s = re.sub(r"\s+", "", s)
    s = re.sub(_STRIP, "", s)
    return s


def track_hit(local: str, remote: str, floor: float = 0.75) -> tuple[bool, float]:
    """等值 / 互为包含 / 相似度达地板（容忍文件名笔误）任一命中。"""
    a, b = normalize_name(local), normalize_name(remote)
    if not a or not b:
        return False, 0.0
    ratio = difflib.SequenceMatcher(None, a, b).ratio()
    return (a == b or a in b or b in a or ratio >= floor), round(ratio, 3)


def coverage(local_titles: list[str], remote_titles: list[str]) -> tuple[int, int]:
    """曲目表覆盖率：(匹配数, 本地有效曲数)。"""
    total = len([t for t in local_titles if normalize_name(t)])
    matched = 0
    for local in local_titles:
        if any(track_hit(local, remote)[0] for remote in remote_titles):
            matched += 1
    return matched, total


class OnlineGateway:
    """组合 MusicBrainz/Bangumi 客户端与三态缓存；enabled/offline 双开关。

    客户端可注入鸭子类型替身（仅需 search_release/get_release /
    search_subject/get_subject/get_related），供测试回放。
    """

    def __init__(self, *, cache=None, mb=None, bg=None, enabled: bool = False) -> None:
        self.cache = cache
        self.mb = mb
        self.bg = bg
        self.enabled = enabled
        self.offline = False

    def set_offline(self, offline: bool) -> None:
        """一键离线：运行中即时掐断后续全部请求（不影响已缓存证据）。"""
        self.offline = bool(offline)

    def _check_gate(self) -> None:
        if not self.enabled or self.offline:
            raise OnlineDisabled("联网识别已禁用或处于离线模式")

    @staticmethod
    def _key(prefix: str, *parts: str) -> str:
        return prefix + "|" + "|".join(normalize_name(part) or "-" for part in parts)

    # ------------------------------------------------------------------
    # 发行证据（MusicBrainz）
    # ------------------------------------------------------------------
    def lookup_release(self, artist: str, album_title: str,
                       track_titles: list[str]) -> dict | None:
        self._check_gate()
        if not (album_title or "").strip():
            return None
        key = self._key("mb", artist, album_title)
        state, payload = self.cache.get(key) if self.cache else ("miss", None)
        if state == "hit":
            return payload or None
        if state == "negative":
            return None
        result = self._fetch_release(artist, album_title, track_titles)
        if self.cache:
            if result:
                self.cache.put_hit(key, result)
            else:
                self.cache.put_negative(key)
        return result

    def _fetch_release(self, artist: str, album_title: str,
                       track_titles: list[str]) -> dict | None:
        query = f"{(artist or '').strip()} {album_title.strip()}".strip()
        rows = self.mb.search_release(query)
        ordered = sorted(rows, key=lambda r: -r.get("score", 0))[:3]
        detail_failures = 0
        detail_tried = 0
        for row in ordered:
            if row.get("score", 0) < 50:
                continue
            detail_tried += 1
            try:
                detail = self.mb.get_release(row["id"])
            except TransportError:
                detail_failures += 1
                continue
            matched, total = coverage(track_titles or [], detail.get("track_titles") or [])
            if track_titles and total and matched == 0:
                continue        # 曲表完全对不上 → 大概率同名异发行，跳过
            return {
                "mbid": detail.get("id") or row.get("id") or "",
                "title": detail.get("title") or "",
                "artist": detail.get("artist") or "",
                "date": detail.get("date") or "",
                "barcode": detail.get("barcode") or "",
                "catalog_number": detail.get("catalog_number") or "",
                "label": detail.get("label") or "",
                "coverage": f"{matched}/{total}" if total else "",
            }
        if detail_tried and detail_failures >= detail_tried:
            raise TransportError("发行详情全部获取失败")
        return None

    # ------------------------------------------------------------------
    # 作品证据（Bangumi）
    # ------------------------------------------------------------------
    def resolve_work(self, album_title: str) -> dict | None:
        self._check_gate()
        title = (album_title or "").strip()
        if not title or self.bg is None:
            return None
        key = self._key("bg", title)
        state, payload = self.cache.get(key) if self.cache else ("miss", None)
        if state == "hit":
            return payload or None
        if state == "negative":
            return None
        result = self._fetch_work(title)
        if self.cache:
            if result:
                self.cache.put_hit(key, result)
            else:
                self.cache.put_negative(key)
        return result

    def _fetch_work(self, title: str) -> dict | None:
        rows = self.bg.search_subject(title, type_=3)
        want = normalize_name(title)
        best = None
        for row in rows:
            name = row.get("name") or ""
            norm = normalize_name(name)
            if not norm:
                continue
            if norm == want or ((norm in want or want in norm) and len(norm) >= 8):
                best = row
                break
        if best is None:
            return None
        subject = self.bg.get_subject(best["id"])
        related = self.bg.get_related(best["id"]) or []
        works = [{"id": r.get("id"), "name": r.get("name"), "relation": r.get("relation")}
                 for r in related if r.get("type") == 4]
        return {
            "subject_id": subject.get("id"),
            "name": subject.get("name") or "",
            "name_cn": subject.get("name_cn") or "",
            "date": subject.get("date") or "",
            "label": subject.get("label") or "",
            "catalog_number": subject.get("catalog_number") or "",
            "works": works,
        }

    # ------------------------------------------------------------------
    # 一次补齐（发行 + 作品）
    # ------------------------------------------------------------------
    def enrich_album(self, artist: str, album_title: str,
                     track_titles: list[str]) -> dict:
        """单张专辑的联网补证；单项失败不拖垮另一项（返回里留 None）。"""
        self._check_gate()
        out: dict = {"mb": None, "bg": None,
                     "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
        try:
            out["mb"] = self.lookup_release(artist, album_title, track_titles)
        except TransportError:
            out["mb"] = None
        try:
            out["bg"] = self.resolve_work(album_title)
        except TransportError:
            out["bg"] = None
        return out
