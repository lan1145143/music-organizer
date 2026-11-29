"""Phase 2a：两级目录规范冻结（`歌手/年份 - 专辑名/`）+ 同发行多格式后缀。

AGENTS.md §3 已冻结业务规则：
- 普通专辑两级目录 = `歌手/年份 - 专辑名/`（散曲与整夹统一；缺年份省略并轻提醒）；
- 模板 A/B 退役（Settings.template 仅兼容旧配置，不再消费，传什么都不分叉）；
- 同一发行并存多套格式 → 二级目录加 ` [FLAC]`/` [MP3]` 后缀；单一格式保持干净。
ACGN 作品目录与合辑目录留待 Phase 4（本阶段不涉及）。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.domain import naming  # noqa: E402
from app.domain.models import SourceRoot, Unit, UnitKind  # noqa: E402
from app.scan.scanner import Scanner  # noqa: E402
from tests.fixtures import make_wav  # noqa: E402


def scan(path: Path):
    return Scanner().scan_source(SourceRoot(path=str(path)))


def _build(tmp_path: Path, units: list[Unit], template: str = "A"):
    """按勾选单元生成计划（真实 PlanBuilder 链路）。"""
    from app.planning.plan import PlanBuilder, PlanOptions
    for unit in units:
        unit.checked = True
    builder = PlanBuilder(PlanOptions(target_root=str(tmp_path / "target"),
                                      template=template))
    return builder.build(units, source_roots=[str(tmp_path / "src")])


def _track_unit(tmp_path: Path, name: str, *, album: str, artist: str,
                year: str, fmt: str = "flac", title: str = "曲") -> Unit:
    p = tmp_path / "src" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"x")
    unit = Unit(kind=UnitKind.TRACK.value, path=str(p), name=name,
                title=title, artist=artist, album=album, album_artist=artist)
    unit.fmt = fmt
    unit.year = year
    return unit


def _album_unit(tmp_path: Path, name: str, files: list[str], *, album: str,
                artist: str, year: str, fmt: str = "flac") -> Unit:
    d = tmp_path / "src" / name
    d.mkdir(parents=True, exist_ok=True)
    audio: list[str] = []
    for fn in files:
        (d / fn).write_bytes(b"x")
        audio.append(str(d / fn))
    unit = Unit(kind=UnitKind.ALBUM.value, path=str(d), name=name,
                album=album, album_artist=artist, audio_files=audio)
    unit.fmt = fmt
    unit.year = year
    return unit


# ---------------------------------------------------------------------------
# 专辑层 = 年份 - 专辑名（散曲）
# ---------------------------------------------------------------------------
def test_track_album_layer_with_year(tmp_path):
    """散曲有年份 → `歌手/2020 - 专辑/`。"""
    track = _track_unit(tmp_path, "a.flac", album="专辑", artist="歌手", year="2020")
    plan = _build(tmp_path, [track])
    item = plan.items[0]
    assert Path(item.target).parent.name == "2020 - 专辑"
    assert Path(item.target).parent.parent.name == "歌手"


def test_track_album_layer_without_year_reminder(tmp_path):
    """缺年份 → 省略年份落 `歌手/专辑/`，并给出轻提醒（不阻断）。"""
    track = _track_unit(tmp_path, "a.flac", album="专辑", artist="歌手", year="")
    plan = _build(tmp_path, [track])
    item = plan.items[0]
    assert Path(item.target).parent.name == "专辑"
    assert item.status == "ready"
    assert any("年份" in m for m in item.messages), "缺年份应有提醒"


# ---------------------------------------------------------------------------
# 专辑层 = 年份 - 专辑名（整夹）
# ---------------------------------------------------------------------------
def test_album_layer_with_year(tmp_path):
    """整夹有年份 → 目标专辑层 `2020 - 专辑`（内部仍原样）。"""
    album = _album_unit(tmp_path, "专辑A", ["a.flac", "b.flac", "c.flac"],
                        album="专辑", artist="歌手", year="2020")
    plan = _build(tmp_path, [album])
    item = plan.items[0]
    assert Path(item.target).name == "2020 - 专辑"
    assert Path(item.target).parent.name == "歌手"


def test_album_layer_without_year_reminder(tmp_path):
    """整夹缺年份 → 省略 + 轻提醒。"""
    album = _album_unit(tmp_path, "专辑A", ["a.flac", "b.flac", "c.flac"],
                        album="专辑", artist="歌手", year="")
    plan = _build(tmp_path, [album])
    item = plan.items[0]
    assert Path(item.target).name == "专辑"
    assert any("年份" in m for m in item.messages)


# ---------------------------------------------------------------------------
# 模板 A/B 退役（目录规范冻结，传什么都不分叉）
# ---------------------------------------------------------------------------
def test_template_setting_frozen(tmp_path):
    """template="A" 与 "B" 产出完全一致（冻结规范，设置退役）。"""
    track = _track_unit(tmp_path, "a.flac", album="专辑", artist="歌手", year="2020")
    plan_a = _build(tmp_path, [track], template="A")
    track2 = _track_unit(tmp_path, "a.flac", album="专辑", artist="歌手", year="2020")
    plan_b = _build(tmp_path, [track2], template="B")
    assert plan_a.items[0].target == plan_b.items[0].target
    assert Path(plan_a.items[0].target).parent.name == "2020 - 专辑"


# ---------------------------------------------------------------------------
# 同发行多格式后缀
# ---------------------------------------------------------------------------
def test_format_suffix_when_multi_format(tmp_path):
    """同艺术家+同专辑名、FLAC 与 MP3 并存 → 目录加 [FLAC]/[MP3] 后缀。"""
    flac = _album_unit(tmp_path, "flac版", ["a.flac"],
                       album="专辑", artist="歌手", year="2020", fmt="flac")
    mp3 = _album_unit(tmp_path, "mp3版", ["b.mp3"],
                      album="专辑", artist="歌手", year="2020", fmt="mp3")
    plan = _build(tmp_path, [flac, mp3])
    targets = {Path(i.target).name for i in plan.items}
    assert targets == {"2020 - 专辑 [FLAC]", "2020 - 专辑 [MP3]"}, targets


def test_no_suffix_single_format(tmp_path):
    """单一格式 → 保持干净的 `年份 - 专辑名/`。"""
    flac = _album_unit(tmp_path, "flac版", ["a.flac"],
                       album="专辑", artist="歌手", year="2020", fmt="flac")
    plan = _build(tmp_path, [flac])
    assert Path(plan.items[0].target).name == "2020 - 专辑"


def test_mixed_format_album_no_suffix(tmp_path):
    """整夹内部混合格式 → 不参与后缀判定；同名目标撞车照旧 (2) 改名（零覆盖）。"""
    mixed = _album_unit(tmp_path, "混合", ["a.flac", "b.mp3"],
                        album="专辑", artist="歌手", year="2020", fmt="flac")
    flac = _album_unit(tmp_path, "flac版", ["c.flac"],
                       album="专辑", artist="歌手", year="2020", fmt="flac")
    plan = _build(tmp_path, [mixed, flac])
    names = [Path(i.target).name for i in plan.items]
    assert names == ["2020 - 专辑", "2020 - 专辑 (2)"], names
    assert all("[" not in n for n in names), "混合格式不触发任何后缀"


def test_suffix_needs_same_artist_and_album(tmp_path):
    """不同艺术家（或不同专辑名）不算同发行 → 互不加后缀。"""
    a = _album_unit(tmp_path, "甲", ["a.flac"],
                    album="专辑", artist="歌手A", year="2020", fmt="flac")
    b = _album_unit(tmp_path, "乙", ["b.mp3"],
                    album="专辑", artist="歌手B", year="2020", fmt="mp3")
    c = _album_unit(tmp_path, "丙", ["c.mp3"],
                    album="另一张", artist="歌手A", year="2020", fmt="mp3")
    plan = _build(tmp_path, [a, b, c])
    assert all(Path(i.target).name == "2020 - 专辑" or
               Path(i.target).name == "2020 - 另一张" for i in plan.items)
    assert all("[" not in Path(i.target).name for i in plan.items)


def test_suffix_coexists_with_disk_conflict_rename(tmp_path):
    """后缀目录与磁盘已有同名 → 自动改名 (2)，绝不覆盖。"""
    flac = _album_unit(tmp_path, "flac版", ["a.flac"],
                       album="专辑", artist="歌手", year="2020", fmt="flac")
    mp3 = _album_unit(tmp_path, "mp3版", ["b.mp3"],
                      album="专辑", artist="歌手", year="2020", fmt="mp3")
    existing = tmp_path / "target" / "歌手" / "2020 - 专辑 [FLAC]"
    existing.mkdir(parents=True)
    plan = _build(tmp_path, [flac, mp3])
    by_ext = {("[" in Path(i.target).name and Path(i.target).name) or "" : i
              for i in plan.items}
    flac_item = next(i for i in plan.items if "[FLAC]" in i.target)
    assert Path(flac_item.target) != existing, "绝不指向已存在目录"
    assert "(2)" in Path(flac_item.target).name


def test_suffix_mentioned_in_preview_details(tmp_path):
    """预览透明：加后缀的项在明细中说明多格式共存。"""
    flac = _album_unit(tmp_path, "flac版", ["a.flac"],
                       album="专辑", artist="歌手", year="2020", fmt="flac")
    mp3 = _album_unit(tmp_path, "mp3版", ["b.mp3"],
                      album="专辑", artist="歌手", year="2020", fmt="mp3")
    plan = _build(tmp_path, [flac, mp3])
    for item in plan.items:
        assert any("多格式" in d for d in item.details), item.details


def test_suffix_for_tracks_same_release(tmp_path):
    """散曲与散曲同名发行多格式 → 同样加后缀（归组不分整夹散曲）。"""
    flac = _track_unit(tmp_path, "a.flac", album="单曲集", artist="歌手",
                       year="2021", fmt="flac")
    mp3 = _track_unit(tmp_path, "b.mp3", album="单曲集", artist="歌手",
                      year="2021", fmt="mp3")
    plan = _build(tmp_path, [flac, mp3])
    targets = {Path(i.target).parent.name for i in plan.items}
    assert targets == {"2021 - 单曲集 [FLAC]", "2021 - 单曲集 [MP3]"}, targets


# ---------------------------------------------------------------------------
# 超长兜底回归锁定
# ---------------------------------------------------------------------------
def test_fit_target_path_guards_long_suffix_name(tmp_path):
    """年份+长专辑名+后缀超长 → 仍由 fit_target_path 自动截断兜底。"""
    long_album = "很长的专辑名" * 30          # 180 字
    album = _album_unit(tmp_path, "长名", ["a.flac"],
                        album=long_album, artist="歌手", year="2020", fmt="flac")
    mp3 = _album_unit(tmp_path, "mp3版", ["b.mp3"],
                      album=long_album, artist="歌手", year="2020", fmt="mp3")
    plan = _build(tmp_path, [album, mp3])
    for item in plan.items:
        assert len(str(item.target)) <= naming.MAX_PATH, len(str(item.target))


# ---------------------------------------------------------------------------
# 扫描链路端到端（真实 make_wav + 标签年份）
# ---------------------------------------------------------------------------
def test_scanner_year_flows_into_target(tmp_path):
    """真实扫描链路：整夹统一年份标签 → 目标 `歌手/2022 - 专辑/`。"""
    src = tmp_path / "src"
    d = src / "专辑目录"
    d.mkdir(parents=True)
    for n in (1, 2, 3):
        make_wav(d / f"0{n}.wav", seconds=0.2,
                 tags={"title": f"曲{n}", "artist": "歌手", "album": "专辑",
                       "album_artist": "歌手", "track": n, "year": "2022"})
    outcome = scan(src)
    album = [u for u in outcome.units if u.is_album][0]
    album.checked = True
    plan = _build_from_scan(tmp_path, [album])
    assert Path(plan.items[0].target).name == "2022 - 专辑"


def _build_from_scan(tmp_path: Path, units: list[Unit]):
    from app.planning.plan import PlanBuilder, PlanOptions
    for unit in units:
        unit.checked = True
    builder = PlanBuilder(PlanOptions(target_root=str(tmp_path / "target")))
    return builder.build(units, source_roots=[str(tmp_path / "src")])
