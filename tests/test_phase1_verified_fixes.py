"""Phase 1 文件安全止血与已验证误识别修复（评审文档 5 项已验证缺陷回归）。

- #1 _consistent_album 忽略空专辑标签 → 任一文件缺标签即不判一致（防边界误扩大）
- #2 _merge_multidisc 同名异艺人合并 → 艺术家证据冲突时不合并（零误合并）
- #3 _companion_materials 白名单 + 来源根守卫（.xlsx 等无关文件不连带、不越来源根）
- #4 audio_signature 哈希失败静默跳过 → 失败上抛并写 hash_failures 明细（防误报确定重复）
- #5 move_tree 删除前未拦截新增/移除文件 → 快照比对补全（防跨盘数据丢失）
- 追加项：isolation_log.txt 迁出用户音乐库（日志必须存工具数据目录）

场景来自《音乐整理项目评审与迭代上下文》"临时样例已验证的问题"，全部在隔离
临时目录内验证，绝不触碰真实音乐库。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.domain.models import PlanStatus, SourceRoot, Unit, UnitKind  # noqa: E402
from app.operations import fsops  # noqa: E402
from app.paths import DataPaths  # noqa: E402
from app.scan.album_detect import detect_candidates  # noqa: E402
from app.scan.audio import AudioMeta  # noqa: E402
from app.scan.duplicates import detect_duplicates  # noqa: E402
from app.scan.scanner import Scanner  # noqa: E402
from app.services import AppService  # noqa: E402
from tests.fixtures import make_cue, make_wav  # noqa: E402


def scan(path: Path):
    return Scanner().scan_source(SourceRoot(path=str(path)))


def meta(path: str, **kw) -> AudioMeta:
    m = AudioMeta(path=path, fmt=kw.pop("fmt", "wav"), size=kw.pop("size", 10))
    for key, value in kw.items():
        setattr(m, key, value)
    return m


# ---------------------------------------------------------------------------
# 缺陷 #1：_consistent_album 忽略空专辑标签（边界误扩大）
# ---------------------------------------------------------------------------
def test_partial_album_tags_do_not_form_album(tmp_path):
    """3 首中仅 1 首有专辑标签 → 不得按"标签一致"立整夹候选（边界误扩大）。"""
    src = tmp_path / "src"
    d = src / "部分标签"
    d.mkdir(parents=True)
    for n in (1, 2, 3):
        tags = {"title": f"曲{n}", "artist": "歌手", "track": n}
        if n == 1:
            tags["album"] = "某专辑"
        make_wav(d / f"0{n}.wav", seconds=0.2, tags=tags)
    outcome = scan(src)
    albums = [u for u in outcome.units if u.is_album]
    assert albums == [], "部分文件缺专辑标签时不得误判为整夹"
    tracks = [u for u in outcome.units if u.is_track]
    assert len(tracks) == 3


def test_all_files_tagged_still_form_album(tmp_path):
    """回归锁定：全部文件同专辑标签 → 整夹判定不受严格化影响。"""
    src = tmp_path / "src"
    d = src / "全标签"
    d.mkdir(parents=True)
    for n in (1, 2, 3):
        make_wav(d / f"0{n}.wav", seconds=0.2,
                 tags={"title": f"曲{n}", "artist": "歌手", "album": "专辑",
                       "track": n})
    outcome = scan(src)
    albums = [u for u in outcome.units if u.is_album]
    assert len(albums) == 1 and albums[0].album == "专辑"


def test_cue_candidate_partial_tags_not_adopted_as_title(tmp_path):
    """CUE 无 TITLE 时，部分文件的标签不得冒充整张专辑名（证据不足保持待定）。"""
    d = tmp_path / "cue专辑"
    d.mkdir(parents=True)
    files = []
    metas: dict[str, AudioMeta] = {}
    for n in (1, 2, 3):
        wav = d / f"track{n}.wav"
        make_wav(wav, seconds=0.2, tags={"title": f"曲{n}"})
        files.append(str(wav))
        m = meta(files[-1], title=f"曲{n}", track=n)
        if n == 1:
            m.album = "冒充专辑"
        metas[files[-1]] = m
    lines = []
    for n in (1, 2, 3):
        lines.append(f'FILE "track{n}.wav" WAVE')
        lines.append(f"  TRACK {n:02d} AUDIO")
        lines.append(f'    TITLE "曲{n}"')
        mm, ss = divmod((n - 1) * 15, 60)
        lines.append(f"    INDEX 01 {mm:02d}:{ss:02d}:00")
    cue = d / "album.cue"
    cue.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")

    cands = detect_candidates(str(d), files, [str(cue)], metas)
    assert len(cands) == 1
    cand = cands[0]
    assert cand.album_title == "", "部分标签不得作为整张专辑名"
    assert cand.album_origin == ""
    assert not any("音频标签专辑一致" in e for e in cand.evidence)


# ---------------------------------------------------------------------------
# 缺陷 #2：_merge_multidisc 同名异艺人合并
# ---------------------------------------------------------------------------
def _cue_disc(base: Path, disc_name: str, album: str, performer: str) -> Path:
    d = base / disc_name
    d.mkdir(parents=True)
    make_wav(d / "track1.wav", seconds=0.2)
    make_cue(d / "disc.cue", "track1.wav", album, performer,
             tracks=[(1, "曲一", "")])
    return d


def test_multidisc_same_title_different_artists_not_merged(tmp_path):
    """同名《Greatest Hits》但艺术家不同 → 保持最小边界，绝不自动合并。"""
    src = tmp_path / "src"
    base = src / "Greatest Hits"
    _cue_disc(base, "Disc1", "Greatest Hits", "歌手A")
    _cue_disc(base, "Disc2", "Greatest Hits", "歌手B")
    outcome = scan(src)
    albums = [u for u in outcome.units if u.is_album]
    assert len(albums) == 2, "同名异艺人不得按专辑名自动合并（零误合并）"
    artists = {u.album_artist for u in albums}
    assert artists == {"歌手A", "歌手B"}, "各自保留自己的艺术家归属"


def test_multidisc_partial_artist_evidence_still_merges(tmp_path):
    """回归锁定：仅一碟有 PERFORMER（单头 CUE 常态）→ 同名专辑仍合并。"""
    src = tmp_path / "src"
    base = src / "专辑X"
    _cue_disc(base, "Disc1", "专辑X", "歌手A")
    _cue_disc(base, "Disc2", "专辑X", "")
    outcome = scan(src)
    albums = [u for u in outcome.units if u.is_album]
    assert len(albums) == 1 and albums[0].album_artist == "歌手A"
    assert albums[0].total_discs == 2


def test_multidisc_same_title_same_artist_still_merges(tmp_path):
    """回归锁定：同名同艺人 → 正常合并为多碟整体。"""
    src = tmp_path / "src"
    base = src / "Greatest Hits"
    _cue_disc(base, "Disc1", "Greatest Hits", "歌手A")
    _cue_disc(base, "Disc2", "Greatest Hits", "歌手A")
    outcome = scan(src)
    albums = [u for u in outcome.units if u.is_album]
    assert len(albums) == 1
    assert albums[0].total_discs == 2


# ---------------------------------------------------------------------------
# 缺陷 #3：_companion_materials 范围过宽（白名单 + 来源根守卫）
# ---------------------------------------------------------------------------
def _album_with_companions(tmp_path: Path, parent_files: dict[str, bytes]):
    src = tmp_path / "src"
    album_dir = src / "专辑"
    album_dir.mkdir(parents=True)
    for n in (1, 2, 3):
        make_wav(album_dir / f"0{n} - 歌手 - 曲{n}.wav", seconds=0.2,
                 tags={"title": f"曲{n}", "artist": "歌手", "album": "专辑",
                       "album_artist": "歌手", "track": n})
    for name, data in parent_files.items():
        (src / name).write_bytes(data)
    return src, album_dir


def _build_album_plan(tmp_path: Path, src: Path):
    outcome = scan(src)
    albums = [u for u in outcome.units if u.is_album]
    assert len(albums) == 1
    album = albums[0]
    album.checked = True
    from app.planning.plan import PlanBuilder, PlanOptions
    builder = PlanBuilder(PlanOptions(target_root=str(tmp_path / "target")))
    return builder.build([album], source_roots=[str(src)])


def test_companion_xlsx_never_bundled(tmp_path):
    """缺陷#3：上级目录的 .xlsx 等普通文件不得被当作附属资料连带。"""
    src, _album = _album_with_companions(tmp_path, {
        "cover.jpg": b"img", "rip.log": b"log", "notes.xlsx": b"xlsx",
    })
    plan = _build_album_plan(tmp_path, src)
    item = plan.items[0]
    assert item.status == PlanStatus.READY.value
    companions = item.extra.get("companions") or []
    names = {Path(p).name for p in companions}
    assert {"cover.jpg", "rip.log"} <= names, "附件类资料仍应连带"
    assert "notes.xlsx" not in names, "无关文件不得连带（精准搬运）"


def test_companion_whitelist_types(tmp_path):
    """只有附件类扩展名（图片/日志/文本/校验/压缩包）允许连带。"""
    src, _album = _album_with_companions(tmp_path, {
        "a.jpg": b"i", "b.log": b"l", "c.txt": b"t", "d.md5": b"m",
        "e.zip": b"PK", "f.exe": b"MZ", "g.docx": b"D", "h.xlsx": b"X",
    })
    plan = _build_album_plan(tmp_path, src)
    companions = plan.items[0].extra.get("companions") or []
    names = {Path(p).name for p in companions}
    assert names == {"a.jpg", "b.log", "c.txt", "d.md5", "e.zip"}, \
        "exe/docx/xlsx 等非附件文件一律保留原位"


def test_companion_skips_when_boundary_is_source_root(tmp_path):
    """整夹边界=来源根 → 上级在来源根之外，绝不越界带走文件。"""
    src = tmp_path / "src"
    src.mkdir()
    for n in (1, 2, 3):
        make_wav(src / f"0{n}.wav", seconds=0.2,
                 tags={"title": f"曲{n}", "artist": "歌手", "album": "专辑",
                       "track": n})
    (tmp_path / "无关.xlsx").write_bytes(b"x")
    plan = _build_album_plan(tmp_path, src)
    companions = plan.items[0].extra.get("companions") or []
    assert companions == [], "不得从来源根之外的上级收集任何文件"


# ---------------------------------------------------------------------------
# 缺陷 #4：audio_signature 哈希失败静默跳过 → 误报确定重复
# ---------------------------------------------------------------------------
def _album_unit(path: Path, files: list[tuple[str, bytes | None]]) -> Unit:
    """整夹单元；data=None 表示文件不可读（模拟哈希失败）。"""
    path.mkdir(parents=True, exist_ok=True)
    audio: list[str] = []
    total = 0
    for name, data in files:
        fp = path / name
        if data is not None:
            fp.write_bytes(data)
            total += len(data)
        audio.append(str(fp))
    unit = Unit(kind=UnitKind.ALBUM.value, path=str(path), name=path.name,
                album="专辑", audio_files=audio)
    unit.size = total
    unit.file_count = len(files)
    return unit


def test_album_all_hash_fail_no_duplicate_group(tmp_path):
    """缺陷#4：整组哈希失败 → 不得以空集合哈希把两个不可读专辑判为确定重复。"""
    a = _album_unit(tmp_path / "甲", [("x.flac", None), ("y.flac", None)])
    b = _album_unit(tmp_path / "乙", [("x.flac", None), ("y.flac", None)])
    report = detect_duplicates([a, b])
    assert report.exact_count == 0, "哈希全部失败时不得生成确定重复组"
    assert len(report.hash_failures) == 2, "哈希失败必须有明细记录"


def test_album_partial_hash_fail_no_duplicate_group(tmp_path):
    """缺陷#4：可读子集相同、失败部分不同 → 不得按子集误判为确定重复。"""
    a = _album_unit(tmp_path / "甲", [("ok.flac", b"same-bytes"),
                                      ("bonus1.flac", None)])
    b = _album_unit(tmp_path / "乙", [("ok.flac", b"same-bytes"),
                                      ("bonus2.flac", None)])
    report = detect_duplicates([a, b])
    assert report.exact_count == 0, "存在哈希失败的专辑不得参与确定重复判定"
    assert len(report.hash_failures) == 2


def test_track_hash_fail_recorded_in_report(tmp_path):
    """散曲不可读 → 不参与判定且失败明细可见（不再静默吞掉）。"""
    a = Unit(kind=UnitKind.TRACK.value, path=str(tmp_path / "a.flac"),
             name="a.flac", title="a", artist="歌手")
    a.size = 100
    b = Unit(kind=UnitKind.TRACK.value, path=str(tmp_path / "b.flac"),
             name="b.flac", title="b", artist="歌手")
    b.size = 100
    report = detect_duplicates([a, b])
    assert report.exact_count == 0
    assert len(report.hash_failures) == 2


# ---------------------------------------------------------------------------
# 缺陷 #5：move_tree 删除前未拦截新增/移除文件（跨盘数据丢失）
# ---------------------------------------------------------------------------
def _cross_volume(monkeypatch):
    monkeypatch.setattr(fsops, "same_volume", lambda a, b: False)


def test_move_tree_refuses_delete_on_new_file(tmp_path, monkeypatch):
    """缺陷#5：复制开始后来源新增的文件绝不能在删除阶段被一并删除。"""
    _cross_volume(monkeypatch)
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.txt").write_text("a", encoding="utf-8")
    dst = tmp_path / "dst"
    expected = {os.path.normcase(str(src / "a.txt")):
                fsops.file_state(src / "a.txt")}
    (src / "new.txt").write_text("new", encoding="utf-8")  # 复制开始后新增

    result = fsops.move_tree(src, dst, expected=expected)
    assert (src / "new.txt").is_file(), "新增文件绝不能被删除"
    assert (src / "a.txt").is_file(), "来源发生变化 → 必须停止删除"
    assert Path(dst / "a.txt").is_file(), "已校验的目标副本保留"
    assert "新增" in result.message
    assert result.source_left == [str(src)]
    assert not result.removed


def test_move_tree_refuses_delete_on_removed_file(tmp_path, monkeypatch):
    """快照后来源文件被移除 → 与快照不一致，同样停止删除。"""
    _cross_volume(monkeypatch)
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.txt").write_text("a", encoding="utf-8")
    (src / "b.txt").write_text("b", encoding="utf-8")
    dst = tmp_path / "dst"
    expected = {os.path.normcase(str(p)): fsops.file_state(p)
                for p in (src / "a.txt", src / "b.txt")}
    (src / "b.txt").unlink()  # 复制开始后被移除

    result = fsops.move_tree(src, dst, expected=expected)
    assert (src / "a.txt").is_file(), "来源与快照不一致 → 停止删除"
    assert "移除" in result.message
    assert not result.removed


def test_move_tree_self_snapshots_when_expected_missing(tmp_path, monkeypatch):
    """expected 未传（undo 等调用方）→ move_tree 必须在复制前自行快照。"""
    _cross_volume(monkeypatch)
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.txt").write_text("a", encoding="utf-8")
    dst = tmp_path / "dst"
    real_copy = fsops.copy_tree

    def copy_then_add(s, d, *args, **kwargs):
        (s / "late.txt").write_text("late", encoding="utf-8")  # 复制开始后新增
        return real_copy(s, d, *args, **kwargs)

    monkeypatch.setattr(fsops, "copy_tree", copy_then_add)
    result = fsops.move_tree(src, dst)
    assert (src / "late.txt").is_file(), "复制期间新增的文件绝不能被删除"
    assert (src / "a.txt").is_file()
    assert "新增" in result.message


def test_move_tree_deletes_when_unchanged(tmp_path, monkeypatch):
    """回归锁定：来源与快照一致 → 跨盘移动正常删除来源。"""
    _cross_volume(monkeypatch)
    src = tmp_path / "src"
    (src / "sub").mkdir(parents=True)
    (src / "a.txt").write_text("a", encoding="utf-8")
    (src / "sub" / "b.txt").write_text("b", encoding="utf-8")
    dst = tmp_path / "dst"
    result = fsops.move_tree(src, dst)
    assert not src.exists(), "来源无变化时应正常删除"
    assert (dst / "a.txt").is_file() and (dst / "sub" / "b.txt").is_file()
    assert result.verified


# ---------------------------------------------------------------------------
# 追加项：isolation_log 迁出用户音乐库（md 铁律：日志必须存工具数据目录）
# ---------------------------------------------------------------------------
def _service_with_duplicate(tmp_path: Path):
    src = tmp_path / "音乐库"
    for i in range(2):
        sub = src / f"目录{i}"
        sub.mkdir(parents=True)
        make_wav(sub / "晴天.wav", seconds=0.2)
    service = AppService(DataPaths(root=tmp_path / "data"))
    service.register_sources([str(src)])
    service.rescan()
    check = service.run_duplicate_check()
    assert check["exact"] == 1
    return service, src


def test_isolation_log_in_data_dir_not_music_library(tmp_path):
    """isolation_log.txt 必须存放在工具数据目录，严禁写入用户音乐库。"""
    service, src = _service_with_duplicate(tmp_path)
    out = service.isolate_duplicates()
    assert out["moved"] == 1
    log = service.paths.log_dir / "isolation_log.txt"
    assert log.is_file(), "隔离日志必须写入工具数据目录 data/logs/"
    iso = src / "a重复歌曲"
    assert not (iso / "isolation_log.txt").exists(), \
        "用户音乐库内不得出现任何程序日志文件"
    assert "晴天.wav" in log.read_text(encoding="utf-8")
    assert out["isolation_dirs"] == [str(iso)]
