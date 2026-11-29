"""Phase 2b：四维状态拆解（三维落地：发行身份 / 完整程度 / 搬运边界既有）。

AGENTS.md §4 Phase 2；已裁决：作品归属维度随 ACGN/合辑留 Phase 4。
- 发行身份：同名发行（整理用艺术家+年份+专辑名相同、内容不同）→
  `edition_state="pending"` 待定——分别保存绝不合并，仅提醒不阻断；
  同内容副本走确定重复流程不标待定；年份不同者 2a 年份前缀已可区分；
  散曲不参与。
- 完整程度：整夹 CUE 引用缺失 → `completeness="partial"`——缺曲是常态，
  只提醒绝不拦截、绝不拆散；散曲恒空。
- 搬运边界：boundary_path 等既有字段承载，零代码改动。
所有新字段经 Unit.asdict 自动持久化、from_dict 过滤未知键兼容旧 state.json。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.domain import naming  # noqa: E402
from app.domain.models import SourceRoot, Unit  # noqa: E402
from app.planning.review import evaluate_unit  # noqa: E402
from app.scan.scanner import Scanner  # noqa: E402
from app.services import AppService  # noqa: E402
from app.paths import DataPaths  # noqa: E402
from tests.fixtures import make_cue, make_wav  # noqa: E402


def scan(path: Path):
    return Scanner().scan_source(SourceRoot(path=str(path)))


# ---------------------------------------------------------------------------
# 完整程度（整夹）
# ---------------------------------------------------------------------------
def test_album_completeness_complete(tmp_path):
    """CUE 引用齐全 → complete。"""
    src = tmp_path / "src"
    d = src / "专辑"
    d.mkdir(parents=True)
    for n in (1, 2):
        make_wav(d / f"track{n}.wav", seconds=0.2)
    make_cue(d / "album.cue", "track1.wav", "专辑", "歌手",
             tracks=[(1, "曲一", ""), (2, "曲二", "")])
    make_wav(d / "track2.wav", seconds=0.2)  # 确保引用齐全
    outcome = scan(src)
    album = [u for u in outcome.units if u.is_album][0]
    assert album.completeness == "complete"


def test_album_completeness_partial_missing_referenced(tmp_path):
    """CUE 引用了不存在的音频 → partial（缺曲是常态，不拦截不拆散）。"""
    src = tmp_path / "src"
    d = src / "专辑"
    d.mkdir(parents=True)
    make_wav(d / "track1.wav", seconds=0.2)
    # 3 个 FILE 引用，track2/track3 不存在
    lines = []
    for n in (1, 2, 3):
        lines.append(f'FILE "track{n}.wav" WAVE')
        lines.append(f"  TRACK {n:02d} AUDIO")
        lines.append(f'    TITLE "曲{n}"')
        mm, ss = divmod((n - 1) * 15, 60)
        lines.append(f"    INDEX 01 {mm:02d}:{ss:02d}:00")
    (d / "album.cue").write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")
    outcome = scan(src)
    album = [u for u in outcome.units if u.is_album][0]
    assert album.completeness == "partial"
    assert album.status == "ready", "缺曲绝不拦截（不完整专辑照常整理）"
    review = evaluate_unit(album)
    assert any("不完整" in r for r in review.reminders)
    assert review.organizable, "完整程度只是提醒，不是阻断"


def test_loose_tracks_no_completeness_flag(tmp_path):
    """散曲恒空（完整程度只对整夹有意义）。"""
    src = tmp_path / "src"
    src.mkdir(parents=True)
    make_wav(src / "单曲.wav", seconds=0.2,
             tags={"title": "曲", "artist": "歌手", "album": "专辑", "year": "2020"})
    outcome = scan(src)
    track = [u for u in outcome.units if u.is_track][0]
    assert track.completeness == ""


def test_no_cue_album_complete(tmp_path):
    """无 CUE 整夹（成立条件已要求曲号 1..N 连续）→ complete。"""
    src = tmp_path / "src"
    d = src / "抓轨专辑"
    d.mkdir(parents=True)
    for n in (1, 2, 3):
        make_wav(d / f"0{n}.wav", seconds=0.2,
                 tags={"title": f"曲{n}", "artist": "歌手", "album": "专辑",
                       "track": n})
    outcome = scan(src)
    album = [u for u in outcome.units if u.is_album][0]
    assert album.completeness == "complete"


# ---------------------------------------------------------------------------
# 发行身份（同名发行待定）
# ---------------------------------------------------------------------------
def _svc_same_name_albums(tmp_path: Path, *, seconds_a: float, seconds_b: float,
                          year_a: str = "2020", year_b: str = "2020",
                          album: str = "同名专辑"):
    """一个来源、两个子目录各 3 首同名同艺术家专辑（可调时长/年份）。"""
    src = tmp_path / "音乐库"
    for tag, secs, year in (("A", seconds_a, year_a), ("B", seconds_b, year_b)):
        d = src / f"来源{tag}" / album
        for n in (1, 2, 3):
            make_wav(d / f"0{n}.wav", seconds=secs,
                     tags={"title": f"曲{n}", "artist": "歌手", "album": album,
                           "album_artist": "歌手", "track": n, "year": year})
    svc = AppService(DataPaths(root=tmp_path / "data"))
    svc.register_sources([str(src)])
    svc.rescan()
    return svc


def test_edition_pending_same_name_different_content(tmp_path):
    """同（艺术家, 年份, 专辑名）不同内容 → pending + 门禁待复核，分别保存不合并。

    Phase 2c 起 pending 升级为复核门禁（用户裁决的证据冲突类阻断）：
    确认保留前 BLOCKED，确认后 READY。
    """
    svc = _svc_same_name_albums(tmp_path, seconds_a=0.3, seconds_b=0.5)
    albums = [u for u in svc.state.units if u.is_album]
    assert len(albums) == 2
    assert all(u.edition_state == "pending" for u in albums)
    assert all(any("待定" in m for m in u.messages) for u in albums)
    # 目标路径不受影响：计划内照旧 (2) 分别保存，绝不合并
    svc.settings.target_dir = str(tmp_path / "target")
    # 2c：未复核的门禁项默认不勾选；显式勾选后计划 BLOCKED
    svc.set_checked(albums, True, explicit=True)
    plan = svc.build_plan()
    album_items = [i for i in plan.items if i.op == "album_move"]
    assert len(album_items) == 2
    assert all(i.status == "blocked" for i in album_items), \
        "2c：未复核的证据冲突不进入执行"
    for item in album_items:
        review = evaluate_unit(item.extra["unit"])
        assert any("待定" in r for r in review.reminders)
    # 确认保留后 → READY，目标照旧 (2) 分别保存
    svc.resolve_gates([u.id for u in albums])
    svc.apply_default_selection()
    plan2 = svc.build_plan()
    items2 = [i for i in plan2.items if i.op == "album_move"]
    assert len(items2) == 2
    assert Path(items2[0].target).name != Path(items2[1].target).name
    assert all(i.status == "ready" for i in items2)


def test_edition_unique_when_year_differs(tmp_path):
    """同名同年份不同 → 2a 年份前缀已可区分，不标待定。"""
    svc = _svc_same_name_albums(tmp_path, seconds_a=0.3, seconds_b=0.3,
                                year_a="2020", year_b="2021")
    albums = [u for u in svc.state.units if u.is_album]
    assert all(u.edition_state == "" for u in albums)


def test_edition_identical_content_not_pending(tmp_path):
    """同内容两份（完全相同的复制）→ 走确定重复流程，不标待定。"""
    svc = _svc_same_name_albums(tmp_path, seconds_a=0.3, seconds_b=0.3)
    albums = [u for u in svc.state.units if u.is_album]
    assert len(albums) == 2
    assert all(u.edition_state == "" for u in albums)
    svc.run_duplicate_check()          # 重复分组在手动查重后填充
    assert svc.state.duplicate_groups, "同内容副本应进确定重复分组"


def test_edition_not_marked_for_tracks(tmp_path):
    """散曲不参与发行身份判定（同名散曲按直读定稿汇入同目录是既定语义）。"""
    src = tmp_path / "音乐库"
    for tag in ("A", "B"):
        d = src / f"来源{tag}"
        d.mkdir(parents=True)
        make_wav(d / "歌.wav", seconds=0.2,
                 tags={"title": "歌", "artist": "歌手", "album": "同名", "year": "2020"})
    svc = AppService(DataPaths(root=tmp_path / "data"))
    svc.register_sources([str(src)])
    svc.rescan()
    tracks = [u for u in svc.state.units if u.is_track]
    assert all(u.edition_state == "" for u in tracks)


def test_edition_recomputed_on_rescan(tmp_path):
    """重扫先清后标：删掉一份后另一份回到身份唯一；用户勾选保留。"""
    svc = _svc_same_name_albums(tmp_path, seconds_a=0.3, seconds_b=0.5)
    albums = [u for u in svc.state.units if u.is_album]
    assert all(u.edition_state == "pending" for u in albums)
    victim = albums[0]
    keep = albums[1]
    keep.user_checked = False                 # 用户显式取消（跨重扫保留）
    import shutil
    shutil.rmtree(victim.boundary_path)       # 删掉一份专辑目录
    svc.rescan()
    survivor = [u for u in svc.state.units
                if u.is_album and u.status != "missing"]
    assert len(survivor) == 1
    assert survivor[0].edition_state == "", "只剩一份 → 身份唯一，旧标记不残留"
    assert survivor[0].checked is False, "用户显式取消跨重扫保留（P0-4）"


# ---------------------------------------------------------------------------
# 持久化兼容
# ---------------------------------------------------------------------------
def test_state_roundtrip_new_fields():
    """新字段经 asdict 持久化、from_dict 读回。"""
    unit = Unit(kind="album", path="X:/m", name="m", album="专辑")
    unit.edition_state = "pending"
    unit.completeness = "partial"
    data = unit.to_dict()
    assert data["edition_state"] == "pending"
    assert data["completeness"] == "partial"
    restored = Unit.from_dict(data)
    assert restored.edition_state == "pending"
    assert restored.completeness == "partial"


def test_old_state_loads_without_new_fields():
    """旧 state.json（无新字段）→ 默认空串正常加载。"""
    unit = Unit.from_dict({"id": "u1", "kind": "album", "path": "X:/m", "name": "m"})
    assert unit.edition_state == ""
    assert unit.completeness == ""
