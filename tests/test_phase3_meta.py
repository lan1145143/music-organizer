"""Phase 3a：元数据深度只读解析 + 门禁证据升级。

AGENTS.md §4 Phase 3 前半（3b 为歌词/封面配对）：
- 只读解析新增字段：曲号/总曲数、碟号/总碟数、原始发行日期（原始值+规范值并存）、
  条码、目录编号、MusicBrainz 发行 ID、多艺人（TPE1/ARTIST 多值列表）；
- 三套读取器全覆盖（ID3 / MP4 / Vorbis mapping）；
- 整夹发行信息聚合：组内唯一一致才采用，不一致留空 + evidence 提示（只提醒不清理）；
- 门禁证据升级（消化 2c 遗留）：同名组发行标识非空且互不相同 → 正面判定为
  不同发行，不设门禁；证据缺失/相同 → 维持 pending 待复核。
铁律：只读——解析后文件字节与 mtime 一律不变；解析失败字段留空兜底流转。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.domain.models import SourceRoot  # noqa: E402
from app.scan.audio import AudioMeta, _fill_id3, _fill_mapping, _fill_mp4, read_audio  # noqa: E402
from app.scan.scanner import Scanner  # noqa: E402
from app.services import AppService  # noqa: E402
from app.paths import DataPaths  # noqa: E402
from tests.fixtures import make_wav  # noqa: E402


def scan(path: Path):
    return Scanner().scan_source(SourceRoot(path=str(path)))


class _Frame:
    """仿 mutagen Frame：__str__ 返回首个文本（_first 依赖该语义）。"""

    def __init__(self, text, desc: str = ""):
        self.text = [text] if isinstance(text, str) else list(text)
        self.desc = desc

    def __str__(self):
        return str(self.text[0]) if self.text else ""


class _FakeID3:
    def __init__(self, frames: dict[str, list[_Frame]]):
        self._frames = frames

    def get(self, key):
        frames = self._frames.get(key)
        return frames[0] if frames else None

    def getall(self, key):
        return list(self._frames.get(key, []))


class _FakeMapping:
    """仿 VorbisComment：keys() + __getitem__ 返回值列表。"""

    def __init__(self, data: dict[str, list[str]]):
        self._data = dict(data)

    def keys(self):
        return list(self._data.keys())

    def __getitem__(self, key):
        return self._data[key]


# ---------------------------------------------------------------------------
# ID3 读取器（直接喂仿帧对象）
# ---------------------------------------------------------------------------
def test_id3_track_and_disc_totals():
    meta = AudioMeta(path="x.wav", fmt="wav")
    tags = _FakeID3({
        "TIT2": [_Frame("曲名")],
        "TRCK": [_Frame("3/12")],
        "TPOS": [_Frame("1/2")],
    })
    _fill_id3(meta, tags)
    assert meta.track == 3 and meta.track_total == 12
    assert meta.disc == 1 and meta.disc_total == 2


def test_id3_totals_missing_when_no_slash():
    meta = AudioMeta(path="x.wav", fmt="wav")
    _fill_id3(meta, _FakeID3({"TRCK": [_Frame("7")]}))
    assert meta.track == 7 and meta.track_total is None


def test_id3_original_date_raw_value_kept():
    """原始值+规范值并存：year 规范为 2020，TDOR 原始串保留。"""
    meta = AudioMeta(path="x.wav", fmt="wav")
    _fill_id3(meta, _FakeID3({
        "TDRC": [_Frame("2020-03-01")],
        "TDOR": [_Frame("2009-05-20")],
    }))
    assert meta.year == "2020"
    assert meta.raw_date == "2020-03-01"
    assert meta.original_date == "2009-05-20"


def test_id3_multi_artists_list():
    meta = AudioMeta(path="x.wav", fmt="wav")
    _fill_id3(meta, _FakeID3({"TPE1": [_Frame(["歌手A", "歌手B", "歌手C"])]}))
    assert meta.artist == "歌手A"
    assert meta.artists == ["歌手A", "歌手B", "歌手C"]


def test_id3_txxx_release_identifiers():
    meta = AudioMeta(path="x.wav", fmt="wav")
    _fill_id3(meta, _FakeID3({
        "TXXX": [_Frame(["4988001234567"], desc="BARCODE"),
                 _Frame(["VIDL-12345"], desc="CATALOGNUMBER"),
                 _Frame(["1d87e4c0-91aa-4b8c-98fa-4d9b2c4bd6c5"],
                        desc="MusicBrainz Album Id")],
    }))
    assert meta.barcode == "4988001234567"
    assert meta.catalog_number == "VIDL-12345"
    assert meta.mb_release_id == "1d87e4c0-91aa-4b8c-98fa-4d9b2c4bd6c5"


# ---------------------------------------------------------------------------
# Vorbis mapping 读取器（FLAC/OGG 的注释映射）
# ---------------------------------------------------------------------------
def test_mapping_vorbis_release_fields():
    meta = AudioMeta(path="x.flac", fmt="flac")
    _fill_mapping(meta, _FakeMapping({
        "TITLE": ["曲名"],
        "TRACKNUMBER": ["3"],
        "TOTALTRACKS": ["12"],
        "DISCNUMBER": ["1"],
        "TOTALDISCS": ["2"],
        "DATE": ["2020-03-01"],
        "ORIGINALDATE": ["2009-05-20"],
        "BARCODE": ["4988001234567"],
        "CATALOGNUMBER": ["VIDL-12345"],
        "MUSICBRAINZ_ALBUMID": ["1d87e4c0-91aa-4b8c-98fa-4d9b2c4bd6c5"],
        "ARTIST": ["歌手A", "歌手B"],
    }))
    assert meta.track == 3 and meta.track_total == 12
    assert meta.disc == 1 and meta.disc_total == 2
    assert meta.year == "2020" and meta.raw_date == "2020-03-01"
    assert meta.original_date == "2009-05-20"
    assert meta.barcode == "4988001234567"
    assert meta.catalog_number == "VIDL-12345"
    assert meta.mb_release_id == "1d87e4c0-91aa-4b8c-98fa-4d9b2c4bd6c5"
    assert meta.artists == ["歌手A", "歌手B"]


# ---------------------------------------------------------------------------
# MP4 读取器
# ---------------------------------------------------------------------------
class _FakeMP4:
    def __init__(self, data: dict):
        self._data = data

    def get(self, key):
        return self._data.get(key)

    def keys(self):
        return list(self._data.keys())

    def __getitem__(self, key):
        return self._data[key]


def test_mp4_track_disc_tuples_and_freeform():
    meta = AudioMeta(path="x.m4a", fmt="m4a")
    _fill_mp4(meta, _FakeMP4({
        "\xa9nam": ["曲名"],
        "trkn": [(3, 12)],
        "disk": [(1, 2)],
        "\xa9day": ["2020-03-01"],
        "----:com.apple.iTunes:BARCODE": [b"4988001234567"],
        "----:com.apple.iTunes:CATALOGNUMBER": [b"VIDL-12345"],
        "----:com.apple.iTunes:MusicBrainz Album Id":
            [b"1d87e4c0-91aa-4b8c-98fa-4d9b2c4bd6c5"],
    }))
    assert meta.track == 3 and meta.track_total == 12
    assert meta.disc == 1 and meta.disc_total == 2
    assert meta.year == "2020" and meta.original_date == ""
    assert meta.barcode == "4988001234567"
    assert meta.catalog_number == "VIDL-12345"
    assert meta.mb_release_id == "1d87e4c0-91aa-4b8c-98fa-4d9b2c4bd6c5"


# ---------------------------------------------------------------------------
# WAV+ID3 真实文件链路（scanner 落库）
# ---------------------------------------------------------------------------
def _write_rich_wav(path: Path, *, track_tag: str, disc: str = "", tdor: str = "",
                    seconds: float = 0.2,
                    barcode: str = "", catalog: str = "", mbid: str = "",
                    artists: list[str] | None = None, **basic) -> Path:
    make_wav(path, seconds=seconds, tags=basic)
    from mutagen.id3 import ID3, TPOS, TDOR, TDRC, TPE1, TXXX, TRCK
    from mutagen.wave import WAVE
    audio = WAVE(str(path))
    if audio.tags is None:
        audio.add_tags()
    t: ID3 = audio.tags
    t.add(TRCK(encoding=3, text=track_tag))
    if disc:
        t.add(TPOS(encoding=3, text=disc))
    if tdor:
        t.add(TDOR(encoding=3, text=tdor))
    if artists:
        t.add(TPE1(encoding=3, text=artists))
    if barcode:
        t.add(TXXX(encoding=3, desc="BARCODE", text=[barcode]))
    if catalog:
        t.add(TXXX(encoding=3, desc="CATALOGNUMBER", text=[catalog]))
    if mbid:
        t.add(TXXX(encoding=3, desc="MusicBrainz Album Id", text=[mbid]))
    audio.save()
    return path


def test_scanner_track_release_fields(tmp_path):
    """散曲直读落 Unit：条码/目录编号/MB ID/原始日期/多艺人。"""
    src = tmp_path / "src"
    src.mkdir(parents=True)
    _write_rich_wav(
        src / "单曲.wav", track_tag="3/12", disc="1/2", tdor="2009-05-20",
        barcode="4988001234567", catalog="VIDL-12345",
        mbid="1d87e4c0-91aa-4b8c-98fa-4d9b2c4bd6c5",
        artists=["歌手A", "歌手B"],
        title="曲", artist="歌手A", album="专辑", album_artist="歌手A", year="2020")
    outcome = scan(src)
    track = [u for u in outcome.units if u.is_track][0]
    assert track.track_total == 12 and track.disc_total == 2
    assert track.barcode == "4988001234567"
    assert track.catalog_number == "VIDL-12345"
    assert track.mb_release_id == "1d87e4c0-91aa-4b8c-98fa-4d9b2c4bd6c5"
    assert track.original_date == "2009-05-20"
    assert track.artists == ["歌手A", "歌手B"]


def test_scanner_album_release_fields_consistent(tmp_path):
    """整夹聚合：组内条码一致 → 落 Unit。"""
    src = tmp_path / "src"
    d = src / "专辑"
    d.mkdir(parents=True)
    for n in (1, 2, 3):
        _write_rich_wav(
            d / f"0{n}.wav", track_tag=f"{n}/3", barcode="4988001234567",
            catalog="VIDL-12345", title=f"曲{n}", artist="歌手", album="专辑",
            album_artist="歌手", **{"track": n, "year": "2020"})
    outcome = scan(src)
    album = [u for u in outcome.units if u.is_album][0]
    assert album.barcode == "4988001234567"
    assert album.catalog_number == "VIDL-12345"
    assert album.track_total == 3


def test_scanner_album_barcode_conflict_left_empty(tmp_path):
    """整夹条码不一致 → 留空 + evidence 提示（只提醒不清理）。"""
    src = tmp_path / "src"
    d = src / "专辑"
    d.mkdir(parents=True)
    for n, code in ((1, "4988001111111"), (2, "4988002222222"), (3, "4988001111111")):
        _write_rich_wav(
            d / f"0{n}.wav", track_tag=f"{n}/3", barcode=code,
            title=f"曲{n}", artist="歌手", album="专辑", album_artist="歌手",
            **{"track": n, "year": "2020"})
    outcome = scan(src)
    album = [u for u in outcome.units if u.is_album][0]
    assert album.barcode == ""
    assert any("条码" in e and "不一致" in e for e in album.evidence)


# ---------------------------------------------------------------------------
# 门禁证据升级（消化 2c 遗留）
# ---------------------------------------------------------------------------
def _svc_same_name_albums(tmp_path: Path, *, barcode_a: str, barcode_b: str,
                          seconds_a: float = 0.3, seconds_b: float = 0.5):
    src = tmp_path / "音乐库"
    for tag, secs, code in (("A", seconds_a, barcode_a), ("B", seconds_b, barcode_b)):
        d = src / f"来源{tag}" / "同名专辑"
        for n in (1, 2, 3):
            _write_rich_wav(
                d / f"0{n}.wav", track_tag=f"{n}/3", barcode=code, seconds=secs,
                title=f"曲{n}", artist="歌手", album="同名专辑",
                album_artist="歌手", **{"track": n, "year": "2020"})
    svc = AppService(DataPaths(root=tmp_path / "data"))
    svc.register_sources([str(src)])
    svc.rescan()
    svc.settings.target_dir = str(tmp_path / "target")
    return svc


def test_gate_resolved_by_distinct_barcode(tmp_path):
    """同名组条码互异 → 正面判定不同发行，不设门禁 + 提醒。"""
    svc = _svc_same_name_albums(tmp_path, barcode_a="4988001111111",
                                barcode_b="4988002222222")
    albums = [u for u in svc.state.units if u.is_album]
    assert len(albums) == 2
    assert all(u.edition_state == "" for u in albums)
    assert all(u.gate == "" for u in albums), "正面证据消除证据冲突"
    assert all(any("不同发行" in m for m in u.messages) for u in albums)


def test_gate_kept_when_barcode_missing(tmp_path):
    """无条码/标识 → 证据不足，pending 待复核维持。"""
    svc = _svc_same_name_albums(tmp_path, barcode_a="", barcode_b="")
    albums = [u for u in svc.state.units if u.is_album]
    assert all(u.edition_state == "pending" for u in albums)
    assert all(u.gate == "edition_pending" for u in albums)


def test_gate_kept_when_barcode_identical(tmp_path):
    """条码相同但内容不同 → 可疑（可能误标），维持待复核。"""
    svc = _svc_same_name_albums(tmp_path, barcode_a="4988001111111",
                                barcode_b="4988001111111")
    albums = [u for u in svc.state.units if u.is_album]
    assert all(u.edition_state == "pending" for u in albums)
    assert all(u.gate == "edition_pending" for u in albums)


# ---------------------------------------------------------------------------
# 只读铁律 + 兼容
# ---------------------------------------------------------------------------
def test_parsing_is_readonly(tmp_path):
    """只读铁律：解析后文件字节与 mtime 一律不变。"""
    src = tmp_path / "src"
    src.mkdir(parents=True)
    path = _write_rich_wav(src / "a.wav", track_tag="1/3", barcode="111",
                           title="曲", artist="歌手", album="专辑",
                           **{"track": 1, "year": "2020"})
    before = (path.read_bytes(), path.stat().st_mtime_ns)
    scan(src)
    after = (path.read_bytes(), path.stat().st_mtime_ns)
    assert before == after, "只读解析绝不改文件"


def test_old_state_loads_without_release_fields():
    unit_from = __import__("app.domain.models", fromlist=["Unit"]).Unit
    unit = unit_from.from_dict({"id": "u1", "kind": "track", "path": "X:/a", "name": "a"})
    assert unit.barcode == "" and unit.catalog_number == ""
    assert unit.mb_release_id == "" and unit.original_date == ""
    assert unit.artists == []


def test_broken_file_fields_empty(tmp_path):
    """解析失败（内容与扩展名不符）→ 字段空 + 兜底流转不抛错。"""
    src = tmp_path / "src"
    src.mkdir(parents=True)
    (src / "假flac.flac").write_bytes(b"not-a-flac")
    outcome = scan(src)
    track = [u for u in outcome.units if u.is_track][0]
    assert track.barcode == "" and track.mb_release_id == ""
    assert track.status == "ready"  # 兜底流转


# ---------------------------------------------------------------------------
# 详情面板只读展示（offscreen）
# ---------------------------------------------------------------------------
pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402


def test_detail_shows_release_info_offscreen(tmp_path, qapp):
    """详情面板发行信息行：条码/目录编号/原始日期/MB ID/多艺人只读展示。"""
    from app.ui.detail import DetailPanel
    src = tmp_path / "src"
    src.mkdir(parents=True)
    _write_rich_wav(
        src / "单曲.wav", track_tag="1/3", barcode="4988001234567",
        catalog="VIDL-12345", tdor="2009-05-20",
        mbid="1d87e4c0-91aa-4b8c-98fa-4d9b2c4bd6c5",
        artists=["歌手A", "歌手B"],
        title="曲", artist="歌手A", album="专辑", album_artist="歌手A", year="2020")
    outcome = scan(src)
    track = [u for u in outcome.units if u.is_track][0]
    panel = DetailPanel()
    panel.set_theme("light")
    panel.set_unit(track)
    text = panel.album_evidence_card.body.text()
    for needle in ("4988001234567", "VIDL-12345", "2009-05-20",
                   "1d87e4c0-91aa-4b8c-98fa-4d9b2c4bd6c5", "歌手B"):
        assert needle in text, needle


@pytest.fixture
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app
