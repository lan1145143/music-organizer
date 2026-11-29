"""Phase 2c：复核门禁校准（仅证据冲突类阻断）。

AGENTS.md §4 Phase 2「高风险项阻断复核」；已裁决强度：仅两类证据冲突进阻断——
①同名发行待定（edition_pending，Phase 2b 判定）②同名异艺人碟片边界冲突
（boundary_conflict，Phase 1 最小边界保留）。失联仍是独立 blocker；完整程度
缺失/缺艺术家/缺专辑名等继续只提醒（门禁白名单锁定）。门禁项默认不自动勾选、
计划层纵深 BLOCKED（勾选也绝不执行）；用户「确认保留」后回可整理，决议跨重扫
保留。这是对旧红线「唯一拦截=失联」的定向修订（用户裁决），其余红线不变。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.domain import naming  # noqa: E402
from app.domain.models import PlanStatus, SourceRoot, Unit  # noqa: E402
from app.planning.plan import PlanBuilder, PlanOptions  # noqa: E402
from app.planning.review import evaluate_unit, group_of  # noqa: E402
from app.scan.scanner import Scanner  # noqa: E402
from app.services import AppService  # noqa: E402
from app.paths import DataPaths  # noqa: E402
from tests.fixtures import make_cue, make_wav  # noqa: E402


def scan(path: Path):
    return Scanner().scan_source(SourceRoot(path=str(path)))


def _svc_same_name_albums(tmp_path: Path, *, seconds_a: float, seconds_b: float,
                          year_a: str = "2020", year_b: str = "2020"):
    """一个来源、两个子目录各 3 首同名同艺术家专辑（Phase 2b 同款脚手架）。"""
    src = tmp_path / "音乐库"
    for tag, secs, year in (("A", seconds_a, year_a), ("B", seconds_b, year_b)):
        d = src / f"来源{tag}" / "同名专辑"
        for n in (1, 2, 3):
            make_wav(d / f"0{n}.wav", seconds=secs,
                     tags={"title": f"曲{n}", "artist": "歌手", "album": "同名专辑",
                           "album_artist": "歌手", "track": n, "year": year})
    svc = AppService(DataPaths(root=tmp_path / "data"))
    svc.register_sources([str(src)])
    svc.rescan()
    svc.settings.target_dir = str(tmp_path / "target")
    return svc


# ---------------------------------------------------------------------------
# 门禁设置与判定
# ---------------------------------------------------------------------------
def test_gate_edition_pending_blocks(tmp_path):
    """同名发行待定 → 双双 blocker、进需处理组、不可执行。"""
    svc = _svc_same_name_albums(tmp_path, seconds_a=0.3, seconds_b=0.5)
    albums = [u for u in svc.state.units if u.is_album]
    assert len(albums) == 2
    assert all(u.gate == "edition_pending" for u in albums)
    assert all(not u.gate_resolved for u in albums)
    for album in albums:
        review = evaluate_unit(album)
        assert not review.organizable
        assert any("证据冲突待复核" in b for b in review.blockers)
        assert group_of(album) == "needs"
        # 信息性提醒仍在（事实与门禁分离）
        assert any("待定" in r for r in review.reminders)


def test_gate_boundary_conflict_blocks(tmp_path):
    """同名异艺人两碟 → boundary_conflict 门禁；艺术家/目标各自保留（不回退）。"""
    src = tmp_path / "src"
    base = src / "Greatest Hits"
    for disc, performer in (("Disc1", "歌手A"), ("Disc2", "歌手B")):
        d = base / disc
        d.mkdir(parents=True)
        make_wav(d / "track1.wav", seconds=0.2)
        make_cue(d / "disc.cue", "track1.wav", "Greatest Hits", performer,
                 tracks=[(1, "曲一", "")])
    svc = AppService(DataPaths(root=tmp_path / "data"))
    svc.register_sources([str(src)])
    svc.rescan()
    albums = [u for u in svc.state.units if u.is_album]
    assert len(albums) == 2
    assert all(u.gate == "boundary_conflict" for u in albums)
    assert {u.album_artist for u in albums} == {"歌手A", "歌手B"}, \
        "最小边界拆分与各自艺术家归属不回退（Phase 1 行为）"
    for album in albums:
        review = evaluate_unit(album)
        assert not review.organizable
        assert any("同名" in b and "艺术家" in b for b in review.blockers)


def test_gate_resolved_returns_to_ready(tmp_path):
    """确认保留 → 回可整理；信息性提醒仍在（事实不变）。"""
    svc = _svc_same_name_albums(tmp_path, seconds_a=0.3, seconds_b=0.5)
    albums = [u for u in svc.state.units if u.is_album]
    assert svc.resolve_gates([u.id for u in albums]) == 2
    for album in albums:
        assert album.gate_resolved is True
        review = evaluate_unit(album)
        assert review.organizable and not review.blockers
        assert any("待定" in r for r in review.reminders)


def test_gate_resolved_survives_rescan(tmp_path):
    """重扫后 gate 重算、gate_resolved 按单元身份保留。"""
    svc = _svc_same_name_albums(tmp_path, seconds_a=0.3, seconds_b=0.5)
    albums = [u for u in svc.state.units if u.is_album]
    svc.resolve_gates([u.id for u in albums])
    svc.rescan()
    albums2 = [u for u in svc.state.units if u.is_album]
    assert all(u.gate == "edition_pending" for u in albums2), "门禁事实重算"
    assert all(u.gate_resolved for u in albums2), "用户决议跨重扫保留"
    assert all(evaluate_unit(u).organizable for u in albums2)


def test_gate_default_not_auto_checked(tmp_path):
    """门禁项默认不自动勾选（必须经复核）；确认后回默认全勾。"""
    svc = _svc_same_name_albums(tmp_path, seconds_a=0.3, seconds_b=0.5)
    albums = [u for u in svc.state.units if u.is_album]
    assert all(not u.checked for u in albums), "未解决门禁项不自动勾选"
    svc.resolve_gates([u.id for u in albums])
    svc.apply_default_selection()
    assert all(u.checked for u in albums), "复核通过后恢复默认勾选"


# ---------------------------------------------------------------------------
# 计划层纵深防御
# ---------------------------------------------------------------------------
def test_plan_blocks_gated_even_if_checked(tmp_path):
    """勾选的门禁项计划层 BLOCKED，执行 0 项（纵深防御）。"""
    svc = _svc_same_name_albums(tmp_path, seconds_a=0.3, seconds_b=0.5)
    albums = [u for u in svc.state.units if u.is_album]
    svc.set_checked(albums, True, explicit=True)   # 强行勾选也不得执行
    plan = svc.build_plan()
    album_items = [i for i in plan.items if i.op == "album_move"]
    assert len(album_items) == 2
    assert all(i.status == PlanStatus.BLOCKED.value for i in album_items)
    assert all(any("证据冲突待复核" in m for m in i.messages) for i in album_items)
    run = svc.execute_plan(plan)
    assert run.success == 0, "门禁未解决 → 绝不执行"


def test_plan_executes_after_resolve(tmp_path):
    """确认保留后计划 READY、正常执行、目标照旧分别保存。"""
    svc = _svc_same_name_albums(tmp_path, seconds_a=0.3, seconds_b=0.5)
    albums = [u for u in svc.state.units if u.is_album]
    svc.resolve_gates([u.id for u in albums])
    svc.apply_default_selection()          # 复核通过 → 恢复默认全勾
    plan = svc.build_plan()
    album_items = [i for i in plan.items if i.op == "album_move"]
    assert all(i.status == PlanStatus.READY.value for i in album_items)
    assert Path(album_items[0].target).name != Path(album_items[1].target).name
    run = svc.execute_plan(plan)
    assert run.success == 2


# ---------------------------------------------------------------------------
# 门禁白名单（只拦证据冲突，其余仍只提醒）
# ---------------------------------------------------------------------------
def test_gate_whitelist_only_conflicts(tmp_path):
    """不完整/缺艺术家/缺专辑名仍只提醒，绝不进入门禁。"""
    src = tmp_path / "src"
    d = src / "专辑"
    d.mkdir(parents=True)
    make_wav(d / "track1.wav", seconds=0.2)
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
    assert album.gate == "", "完整程度不是门禁"
    review = evaluate_unit(album)
    assert review.organizable and any("不完整" in r for r in review.reminders)


def test_missing_still_separate_blocker(tmp_path):
    """失联 blocker 文案与门禁区分，互不混入。"""
    unit = Unit(kind="album", path="X:/m", name="m")
    unit.status = "missing"
    review = evaluate_unit(unit)
    assert any("来源已失联" in b for b in review.blockers)
    assert not any("证据冲突" in b for b in review.blockers)
    gated = Unit(kind="album", path="X:/n", name="n", album="同名", year="2020")
    gated.gate = "edition_pending"
    review2 = evaluate_unit(gated)
    assert any("证据冲突待复核" in b for b in review2.blockers)
    assert not any("来源已失联" in b for b in review2.blockers)


def test_resolve_gates_batch_and_persist(tmp_path):
    """批量 resolve + state.json 往返持久化。"""
    svc = _svc_same_name_albums(tmp_path, seconds_a=0.3, seconds_b=0.5)
    albums = [u for u in svc.state.units if u.is_album]
    svc.resolve_gates([u.id for u in albums])
    svc2 = AppService(DataPaths(root=tmp_path / "data"))
    albums2 = {u.id: u for u in svc2.state.units if u.is_album}
    assert all(u.gate_resolved for u in albums2.values()), "决议持久化"


def test_evidence_message_transparency(tmp_path):
    """门禁 blocker 含具体冲突描述（同名发行 / 同名异艺术家）。"""
    svc = _svc_same_name_albums(tmp_path, seconds_a=0.3, seconds_b=0.5)
    album = [u for u in svc.state.units if u.is_album][0]
    text = "；".join(evaluate_unit(album).blockers)
    assert "同名" in text
    src = tmp_path / "src"
    base = src / "Greatest Hits"
    for disc, performer in (("Disc1", "歌手A"), ("Disc2", "歌手B")):
        d = base / disc
        d.mkdir(parents=True)
        make_wav(d / "track1.wav", seconds=0.2)
        make_cue(d / "disc.cue", "track1.wav", "Greatest Hits", performer,
                 tracks=[(1, "曲一", "")])
    outcome = scan(src)
    album2 = [u for u in outcome.units if u.is_album][0]
    text2 = "；".join(evaluate_unit(album2).blockers)
    assert "同名" in text2 and "艺术家" in text2


# ---------------------------------------------------------------------------
# 整理中心行内动作（离屏）
# ---------------------------------------------------------------------------
pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402


def test_review_center_gate_action_offscreen(tmp_path, qapp):
    """需处理行的行内动作含「确认保留」，点击后门禁解除。"""
    from app.ui.review_center import ReviewCenterDialog
    svc = _svc_same_name_albums(tmp_path, seconds_a=0.3, seconds_b=0.5)
    album = [u for u in svc.state.units if u.is_album][0]
    dlg = ReviewCenterDialog(svc, None)
    acts = dlg._actions_for(album)
    labels = [label for label, _handler in acts]
    assert any("确认保留" in label for label in labels), labels
    handler = next(h for label, h in acts if "确认保留" in label)
    handler()
    assert album.gate_resolved is True
    assert evaluate_unit(album).organizable


@pytest.fixture
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app
