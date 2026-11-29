"""Phase 4B：联网识别底座（限流客户端 + SQLite 三态缓存 + 网关 + 服务挂接）。

AGENTS.md §4 Phase 4 前置底座（4A 评估报告 §3.25 已归档 work/archive/）：
- MusicBrainz 管发行标识证据、Bangumi 管作品归属证据；
- 全程只读——绝不写音频标签、绝不移动文件，结果只进 evidence/state；
- 不新增门禁类别：发行标识补齐走 §3.23"互异→判定不同发行"既有链路；
- 离线默认关闭；一键离线开关可运行中即时掐断全部请求；
- 零新依赖：stdlib sqlite3 + urllib；联网层全部经 fake transport 回放，
  测试不打真网络。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import Settings  # noqa: E402
from app.domain.models import Unit, UnitKind  # noqa: E402
from app.paths import DataPaths  # noqa: E402
from app.services import AppService  # noqa: E402

from app.online import BangumiClient, MusicBrainzClient, OnlineGateway, SQLiteCache  # noqa: E402
from app.online.gateway import normalize_name, track_hit  # noqa: E402
from app.online.transport import OnlineDisabled, RateLimiter, Transport, TransportError  # noqa: E402


MB_TRACKS = [
    "花ひらく旅立ち - ある仮定、瑠璃色の物語",
    "朝霧のむこう、輝く景色",
    "猫に導かれて",
    "木漏れ日のさす小道を進んだ先に",
    "広がる海、水平線とカモメ",
    "砂浜につけた足跡は波がさらって",
    "大切なものは心に残るだろう",
    "それは明日の自分のへの贈り物",
]

MB_SEARCH = {
    "count": 2,
    "releases": [
        {"id": "rel-1", "score": 100,
         "title": "Summer Session ～ひと夏の冒険～ Summer Pockets Arrange Album",
         "date": "2018-12-29", "country": "JP", "status": "Official"},
        {"id": "rel-2", "score": 90, "title": "Modification of Key Sounds Label",
         "date": "2017-06-23"},
    ],
}
MB_RELEASE = {
    "id": "rel-1",
    "title": "Summer Session 〜ひと夏の冒険〜 Summer Pockets Arrange Album",
    "date": "2018-12-29", "country": "JP", "status": "Official", "barcode": None,
    "artist-credit": [{"artist": {"name": "gaQdan"}, "name": "gaQdan"}],
    "label-info": [{"label": {"name": "Key Sounds Label"}, "catalog-number": "KSLA-0153"}],
    "media": [{"format": "CD", "track-count": 8,
               "tracks": [{"title": t} for t in MB_TRACKS]}],
}

BG_SEARCH = {"results": 1, "list": [
    {"id": 286926, "type": 3,
     "name": "Summer Pockets Arrange Album &quot;Seven's sea&quot;",
     "name_cn": "", "air_date": "2020-05-02"},
]}
BG_SUBJECT = {"id": 286926, "name": "Summer Pockets Arrange Album &quot;Seven's sea&quot;",
              "name_cn": "", "date": "2020-05-02",
              "infobox": [{"key": "厂牌", "value": "Key Sounds Label"},
                          {"key": "商品编号", "value": "KSLA-0107"}],
              "tags": []}
BG_RELATED = [{"id": 200763, "type": 4, "name": "Summer Pockets", "relation": "游戏"}]


class Seq(list):
    """响应序列标记：逐项弹出（int=状态码，dict/list=JSON 体，末项粘滞）。

    与 JSON 数组体区分：普通 list/dict 一律整体作为响应体。
    """


class FakeFetch:
    """路由式假网络：URL 子串 → 响应。

    响应：Seq 序列按调用次序逐个弹出；dict/list → (200, JSON)；
    int → (状态码, b"{}")；异常实例 → raise。记录全部调用。
    """

    def __init__(self, routes: dict[str, object]):
        self.routes = routes
        self.calls: list[dict] = []

    def __call__(self, method: str, url: str, body: bytes | None, headers: dict):
        self.calls.append({"method": method, "url": url,
                           "headers": dict(headers), "body": body})
        for needle, route in self.routes.items():
            if needle in url:
                return self._resolve(route)
        return 404, b"{}"

    def _resolve(self, route):
        if isinstance(route, Seq):
            item = route.pop(0) if len(route) > 1 else route[0]
        else:
            item = route
        if isinstance(item, Exception):
            raise item
        if isinstance(item, int):
            return item, b"{}"
        return 200, json.dumps(item, ensure_ascii=False).encode("utf-8")


def make_transport(fetch: FakeFetch, retry: int = 4) -> Transport:
    return Transport(ua="MusicOrganizerPhase4ASpike/0.1 (test)", limiter=RateLimiter(0.0),
                     retry=retry, sleep=lambda _s: None, fetch=fetch)


# ---------------------------------------------------------------------------
# 限流与传输
# ---------------------------------------------------------------------------
def test_rate_limiter_enforces_min_interval():
    now = [100.0]
    slept: list[float] = []
    limiter = RateLimiter(1.1)
    limiter.clock = lambda: now[0]
    limiter.sleep = slept.append
    limiter.wait()                       # 首次直接放行
    now[0] += 0.2
    limiter.wait()                       # 距上次 0.2s → 应补睡 0.9s
    assert slept == [pytest.approx(0.9)]


def test_transport_retries_on_503_then_succeeds():
    fetch = FakeFetch({"/ws/2/release?query=": Seq([503, 503, MB_SEARCH])})
    t = make_transport(fetch)
    recorded: list[float] = []
    t.sleep = recorded.append
    data = t.request_json("GET", "https://musicbrainz.org/ws/2/release?query=x&fmt=json")
    assert data["count"] == 2
    assert len(recorded) == 2 and recorded[0] == 3.0
    assert len(fetch.calls) == 3
    assert fetch.calls[0]["headers"]["User-Agent"] == "MusicOrganizerPhase4ASpike/0.1 (test)"


def test_transport_raises_after_retries_exhausted():
    fetch = FakeFetch({"/ws/2/release?query=": 503})
    t = make_transport(fetch)
    with pytest.raises(TransportError):
        t.request_json("GET", "https://musicbrainz.org/ws/2/release?query=x&fmt=json")
    assert len(fetch.calls) == 5         # 首发 + 4 次重试


def test_transport_sends_json_body_with_content_type():
    fetch = FakeFetch({"/v0/search/subjects": {"data": []}})
    t = make_transport(fetch)
    t.request_json("POST", "https://api.bgm.tv/v0/search/subjects", body={"keywords": "x"})
    call = fetch.calls[0]
    assert call["headers"]["Content-Type"] == "application/json"
    assert b'"keywords"' in (call["body"] or b"")


# ---------------------------------------------------------------------------
# 三态缓存
# ---------------------------------------------------------------------------
def test_cache_hit_miss_negative_roundtrip(tmp_path):
    cache = SQLiteCache(tmp_path / "cache.sqlite3")
    assert cache.get("k1") == ("miss", None)
    cache.put_hit("k1", {"mbid": "rel-1"})
    assert cache.get("k1") == ("hit", {"mbid": "rel-1"})
    cache.put_negative("k2")
    assert cache.get("k2") == ("negative", None)


def test_cache_ttl_expiry(tmp_path):
    now = [1000.0]
    cache = SQLiteCache(tmp_path / "cache.sqlite3", ttl_hours=1.0, clock=lambda: now[0])
    cache.put_hit("k", {"a": 1})
    now[0] += 30 * 60                     # 半小时 → 仍新鲜
    assert cache.get("k")[0] == "hit"
    now[0] += 2 * 3600                    # 过期 → miss
    assert cache.get("k") == ("miss", None)


def test_cache_corrupt_db_recovered(tmp_path):
    db = tmp_path / "cache.sqlite3"
    db.write_bytes(b"not a sqlite file at all")
    cache = SQLiteCache(db)
    cache.put_hit("k", {"v": 1})
    assert cache.get("k") == ("hit", {"v": 1})


def test_cache_survives_reopen(tmp_path):
    db = tmp_path / "cache.sqlite3"
    SQLiteCache(db).put_negative("nk")
    cache = SQLiteCache(db)
    assert cache.get("nk") == ("negative", None)


# ---------------------------------------------------------------------------
# MusicBrainz / Bangumi 客户端
# ---------------------------------------------------------------------------
def test_mb_search_release_parses_candidates():
    fetch = FakeFetch({"/ws/2/release?query=": MB_SEARCH})
    client = MusicBrainzClient(make_transport(fetch))
    rows = client.search_release("Summer Pockets Arrange Album Summer Session")
    assert rows[0]["id"] == "rel-1" and rows[0]["score"] == 100
    assert "query=Summer" in fetch.calls[0]["url"] and "fmt=json" in fetch.calls[0]["url"]


def test_mb_get_release_normalizes_fields():
    fetch = FakeFetch({"/ws/2/release/rel-1": MB_RELEASE})
    client = MusicBrainzClient(make_transport(fetch))
    rel = client.get_release("rel-1")
    assert rel["artist"] == "gaQdan"
    assert rel["label"] == "Key Sounds Label"
    assert rel["catalog_number"] == "KSLA-0153"
    assert rel["barcode"] == ""                      # None → 空串（缺失语义）
    assert rel["date"] == "2018-12-29"
    assert rel["track_titles"] == MB_TRACKS


def test_bg_search_unescapes_html_entities():
    fetch = FakeFetch({"/search/subject/": BG_SEARCH})
    client = BangumiClient(make_transport(fetch))
    rows = client.search_subject("Summer Pockets Arrange Album", type_=3)
    assert rows[0]["name"] == "Summer Pockets Arrange Album \"Seven's sea\""
    assert rows[0]["id"] == 286926
    assert "type=3" in fetch.calls[0]["url"]


def test_bg_get_subject_and_related():
    # 顺序关键：related URL 包含 detail URL 前缀，长 needle 必须在前
    fetch = FakeFetch({"/v0/subjects/286926/subjects": BG_RELATED,
                       "/v0/subjects/286926": BG_SUBJECT})
    client = BangumiClient(make_transport(fetch))
    subject = client.get_subject(286926)
    assert subject["name"] == "Summer Pockets Arrange Album \"Seven's sea\""
    related = client.get_related(286926)
    assert related[0]["id"] == 200763 and related[0]["relation"] == "游戏"


# ---------------------------------------------------------------------------
# 网关：归一化、覆盖率、缓存、离线开关
# ---------------------------------------------------------------------------
def test_normalize_name_punct_insensitive():
    assert normalize_name("Summer Pockets Arrange Album~ Summer Session ～ひと夏の冒険～") == \
        normalize_name("summer pockets arrange album summer session ひと夏の冒険")
    assert normalize_name("Seven's sea") == normalize_name("Seven s sea")


def test_track_hit_exact_containment_and_typo():
    assert track_hit("猫に導かれて", "猫に導かれて")[0] is True
    assert track_hit("それは明日の自分のへの贈り物", "それは明日の自分への贈り物")[0] is True  # 容错
    assert track_hit("猫に導かれて", "全然別の曲名")[0] is False


def test_gateway_lookup_release_builds_payload(tmp_path):
    fetch = FakeFetch({"/ws/2/release?query=": MB_SEARCH, "/ws/2/release/rel-1": MB_RELEASE})
    gw = OnlineGateway(cache=SQLiteCache(tmp_path / "c.sqlite3"),
                       mb=MusicBrainzClient(make_transport(fetch)), bg=None, enabled=True)
    out = gw.lookup_release("gaQdan", "Summer Pockets Arrange Album", MB_TRACKS)
    assert out["mbid"] == "rel-1"
    assert out["catalog_number"] == "KSLA-0153"
    assert out["coverage"] == "8/8"
    assert out["label"] == "Key Sounds Label"


def test_gateway_lookup_release_cached_second_call_no_fetch(tmp_path):
    fetch = FakeFetch({"/ws/2/release?query=": MB_SEARCH, "/ws/2/release/rel-1": MB_RELEASE})
    cache = SQLiteCache(tmp_path / "c.sqlite3")
    gw = OnlineGateway(cache=cache, mb=MusicBrainzClient(make_transport(fetch)),
                       bg=None, enabled=True)
    gw.lookup_release("gaQdan", "Summer Session", MB_TRACKS)
    assert gw.lookup_release("gaQdan", "Summer Session", MB_TRACKS) is not None
    assert len(fetch.calls) == 2          # 搜索 + 详情各一次，缓存后不再请求


def test_gateway_negative_when_no_plausible_candidate(tmp_path):
    fetch = FakeFetch({"/ws/2/release?query=": {"count": 0, "releases": []}})
    cache = SQLiteCache(tmp_path / "c.sqlite3")
    gw = OnlineGateway(cache=cache, mb=MusicBrainzClient(make_transport(fetch)),
                       bg=None, enabled=True)
    assert gw.lookup_release("nobody", "不存在的专辑", []) is None
    assert gw.lookup_release("nobody", "不存在的专辑", []) is None
    assert len(fetch.calls) == 1          # negative 缓存挡住第二次


def test_gateway_disabled_and_offline_kill_switch(tmp_path):
    fetch = FakeFetch({"/ws/2/release?query=": MB_SEARCH, "/ws/2/release/rel-1": MB_RELEASE})
    gw = OnlineGateway(cache=SQLiteCache(tmp_path / "c.sqlite3"),
                       mb=MusicBrainzClient(make_transport(fetch)), bg=None, enabled=False)
    with pytest.raises(OnlineDisabled):
        gw.lookup_release("a", "b", [])
    gw.enabled = True
    gw.set_offline(True)                  # 一键离线：运行中即时掐断
    with pytest.raises(OnlineDisabled):
        gw.lookup_release("a", "b", [])
    gw.set_offline(False)
    assert gw.lookup_release("gaQdan", "Summer Session", MB_TRACKS) is not None
    assert len(fetch.calls) == 2


def test_gateway_resolve_work_single_hop(tmp_path):
    # 顺序关键：related URL 包含 detail URL 前缀，长 needle 必须在前
    fetch = FakeFetch({"/search/subject/": BG_SEARCH,
                       "/v0/subjects/286926/subjects": BG_RELATED,
                       "/v0/subjects/286926": BG_SUBJECT})
    gw = OnlineGateway(cache=SQLiteCache(tmp_path / "c.sqlite3"),
                       mb=None, bg=BangumiClient(make_transport(fetch)), enabled=True)
    out = gw.resolve_work("Summer Pockets Arrange Album 『Seven's sea』")
    assert out["subject_id"] == 286926
    assert out["works"][0]["id"] == 200763 and out["works"][0]["relation"] == "游戏"
    assert out["label"] == "Key Sounds Label"


def test_gateway_enrich_album_combines_sources(tmp_path):
    fetch = FakeFetch({"/ws/2/release?query=": MB_SEARCH, "/ws/2/release/rel-1": MB_RELEASE,
                       "/search/subject/": BG_SEARCH,
                       "/v0/subjects/286926/subjects": BG_RELATED,
                       "/v0/subjects/286926": BG_SUBJECT})
    gw = OnlineGateway(cache=SQLiteCache(tmp_path / "c.sqlite3"),
                       mb=MusicBrainzClient(make_transport(fetch)),
                       bg=BangumiClient(make_transport(fetch)), enabled=True)
    out = gw.enrich_album("gaQdan", "Summer Pockets Arrange Album", MB_TRACKS)
    assert out["mb"]["mbid"] == "rel-1" and out["bg"]["subject_id"] == 286926
    assert out["fetched_at"]


# ---------------------------------------------------------------------------
# 服务层：证据容器、候选选择、门禁消费、离线
# ---------------------------------------------------------------------------
def test_unit_online_evidence_field_roundtrip():
    unit = Unit()
    assert unit.online_evidence == {}
    unit.online_evidence = {"mb": {"mbid": "rel-1"}}
    data = unit.to_dict()
    assert Unit.from_dict(data).online_evidence == {"mb": {"mbid": "rel-1"}}
    # 旧 state.json 无该键 → 默认空 dict
    legacy = {k: v for k, v in data.items() if k != "online_evidence"}
    assert Unit.from_dict(legacy).online_evidence == {}


def _album(name: str, size: int, **kw) -> Unit:
    unit = Unit(kind=UnitKind.ALBUM.value, path=f"E:\\m\\{name}", name=name)
    unit.album = name
    unit.size = size
    for k, v in kw.items():
        setattr(unit, k, v)
    return unit


def test_online_candidates_selection(tmp_path):
    svc = AppService(DataPaths(root=tmp_path / "data"))
    no_id = _album("专辑A", 100)
    with_id = _album("专辑B", 200, barcode="4933032009191")
    gated = _album("专辑C", 300, barcode="X", gate="edition_pending")
    missing = _album("专辑D", 400)
    missing.status = "missing"
    svc.state.units = [no_id, with_id, gated, missing]
    picked = svc._online_candidates()
    assert {u.name for u in picked} == {"专辑A", "专辑C"}


def test_mark_edition_pending_consumes_online_evidence(tmp_path):
    svc = AppService(DataPaths(root=tmp_path / "data"))
    a = _album("同名专辑", 100, album_artist="歌手")
    b = _album("同名专辑", 222, album_artist="歌手")
    a.online_evidence = {"mb": {"mbid": "rel-1", "catalog_number": "KSLA-0153",
                                "barcode": "", "label": "Key Sounds Label"}}
    b.online_evidence = {"mb": {"mbid": "rel-9", "catalog_number": "KSLA-0160",
                                "barcode": "", "label": "Key Sounds Label"}}
    svc._mark_edition_pending([a, b])
    assert a.gate == "" and b.gate == ""
    assert any("联网" in m for m in a.messages)
    # 联网证据相同 → 本地内容不同仍待定（独立副本）
    b.online_evidence = {"mb": dict(a.online_evidence["mb"])}
    svc._mark_edition_pending([a, b])
    assert a.gate == "edition_pending" and b.gate == "edition_pending"
    # 单边有证据（另一边缺失）→ 证据不足维持待定
    b.online_evidence = {}
    svc._mark_edition_pending([a, b])
    assert a.gate == "edition_pending"


def test_enrich_online_disabled_by_default(tmp_path):
    svc = AppService(DataPaths(root=tmp_path / "data"))
    svc.state.units = [_album("专辑A", 100)]
    result = svc.enrich_online()
    assert result["skipped"] and result["enriched"] == 0
    assert svc.state.units[0].online_evidence == {}


def test_enrich_online_flow_resolves_gate(tmp_path):
    svc = AppService(DataPaths(root=tmp_path / "data"))
    svc.settings.online_enabled = True           # 网关双开关之一（settings）
    a = _album("同名专辑", 100, album_artist="歌手")
    b = _album("同名专辑", 222, album_artist="歌手")
    svc.state.units = [a, b]
    svc._mark_edition_pending(svc.state.units)
    assert a.gate == "edition_pending"

    class FakeMB:
        def search_release(self, query, limit=25):
            return [{"id": "rel-1", "score": 100, "title": "同名专辑"}]

        def get_release(self, mbid):
            return {"id": "rel-1", "title": "同名专辑", "date": "2018-12-29",
                    "barcode": "", "artist": "歌手", "label": "Label",
                    "catalog_number": "KSLA-0153", "track_titles": ["曲1", "曲2"]}

    svc.gateway = OnlineGateway(cache=SQLiteCache(tmp_path / "c.sqlite3"),
                                mb=FakeMB(), bg=None, enabled=True)
    result = svc.enrich_online()
    assert result["enriched"] == 2 and not result.get("skipped")
    assert a.online_evidence["mb"]["catalog_number"] == "KSLA-0153"
    assert a.gate == "edition_pending"    # 两单元同查询 → 同证据 → 不足以判定
    # 单边证据改为互异发行（独立 mbid+目录编号，无共同标识）→ 重算后门禁解除
    a.online_evidence = {"mb": {"mbid": "rel-2", "catalog_number": "KSLA-0002",
                                "barcode": ""}}
    svc._mark_edition_pending(svc.state.units)
    assert a.gate == "" and b.gate == ""


def test_enrich_online_offline_flag_blocks(tmp_path):
    svc = AppService(DataPaths(root=tmp_path / "data"))
    svc.state.units = [_album("专辑A", 100)]

    class Boom:
        def search_release(self, *args, **kwargs):
            raise AssertionError("离线模式下不应发起任何请求")

    svc.gateway = OnlineGateway(cache=SQLiteCache(tmp_path / "c.sqlite3"),
                                mb=Boom(), bg=None, enabled=True)
    svc.gateway.set_offline(True)
    result = svc.enrich_online()
    assert result["skipped"] == "offline" and result["enriched"] == 0


def test_settings_fields_defaults_and_persistence(tmp_path):
    svc = AppService(DataPaths(root=tmp_path / "data"))
    assert svc.settings.online_enabled is False       # 默认关
    assert svc.settings.online_proxy == ""
    assert svc.settings.online_offline is False
    assert svc.gateway.enabled is False
    svc.settings.online_enabled = True
    svc.save_settings()                               # 保存后内存网关立即可用
    assert svc.gateway.enabled is True
    svc2 = AppService(DataPaths(root=tmp_path / "data"))
    assert svc2.settings.online_enabled is True
    assert svc2.gateway.enabled is True               # 重启后从 settings 恢复
    assert Settings.from_dict({"online_proxy": "http://127.0.0.1:7890"}).online_proxy == \
        "http://127.0.0.1:7890"


def test_detail_release_lines_include_online_evidence():
    pytest.importorskip("PySide6")
    from app.ui.detail import _release_info_lines
    unit = Unit(kind=UnitKind.ALBUM.value)
    unit.online_evidence = {"mb": {"title": "Summer Session", "date": "2018-12-29",
                                   "barcode": "", "catalog_number": "KSLA-0153",
                                   "label": "Key Sounds Label", "coverage": "8/8"},
                            "bg": {"name": "Summer Pockets Arrange Album", "works": [
                                {"id": 200763, "name": "Summer Pockets", "relation": "游戏"}]}}
    text = " ".join(line for _, line in _release_info_lines(unit))
    assert "联网" in text and "KSLA-0153" in text and "8/8" in text
    assert "Summer Pockets" in text and "游戏" in text
    # 无联网证据时不显示
    assert not any("联网" in line for _, line in _release_info_lines(Unit()))


# ---------------------------------------------------------------------------
# 设置界面：联网识别区
# ---------------------------------------------------------------------------
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def test_settings_dialog_online_section(tmp_path, qapp):
    pytest.importorskip("PySide6")
    from app.ui.settings_dialog import SettingsDialog
    svc = AppService(DataPaths(root=tmp_path / "data"))
    dialog = SettingsDialog(svc)
    assert dialog.online_check.isChecked() is False      # 默认关
    dialog.online_check.setChecked(True)
    dialog.proxy_edit.setText("http://127.0.0.1:7890")
    dialog._apply()
    assert svc.settings.online_enabled is True
    assert svc.settings.online_proxy == "http://127.0.0.1:7890"
    assert svc.gateway.enabled is True
    assert json.loads((tmp_path / "data" / "settings.json").read_text(encoding="utf-8"))[
        "online_enabled"] is True
    # 一键离线复选：离线时网关即使 enabled 也拒绝请求
    dialog.offline_check.setChecked(True)
    dialog._apply()
    assert svc.settings.online_offline is True
    assert svc.gateway.enabled is False


@pytest.fixture
def qapp():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    yield app
