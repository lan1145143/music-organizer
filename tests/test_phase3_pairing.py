"""Phase 3b：歌词多语种/变体配对 + 封面角色配对。

AGENTS.md §4 Phase 3「多语种本地歌词与封面角色配对」+ 评审上下文
「歌词需要支持一首歌多种语言/版本；封面区分封面、封底、内页」。

歌词（**保守红线解读**）：只有带**显式语言/变体标记**（中文/日语/英文/
罗马音/拼音/双语/伴奏/off vocal…）且剥离标记后基础名仍命中同一曲目的
歌词才作为该曲的追加歌词自动绑定；无标记的第二份一律维持「待关联」
（“拿不准留待关联”红线不变）。三级匹配优先级、`.txt` 永不按歌词、
未勾选不移动、只读铁律全部不变。

封面：新增只读标注 `cover_role`（front/back/inner/disc/obi），
`role` 枚举不变（零兼容风险），不参与任何移动/执行决策。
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
from app.scan.attachments import classify, cover_role  # noqa: E402
from app.scan.lyrics_recognizer import (LyricsInfo, TrackCandidate,  # noqa: E402
                                        match_lyrics_in_dir, split_language_tag)
from app.scan.scanner import Scanner  # noqa: E402
from tests.fixtures import make_wav  # noqa: E402


def scan(path: Path):
    return Scanner().scan_source(SourceRoot(path=str(path)))


def _lrc(path: Path, title: str = "", body: str = "[00:01.00]la\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    header = f"[ti:{title}]\n" if title else ""
    path.write_text(header + body, encoding="utf-8")
    return path


def _cand(path: Path, title: str) -> TrackCandidate:
    return TrackCandidate(key=str(path), name=Path(path).stem, title=title,
                          artist="歌手", path=str(path))


def _info(path: Path) -> LyricsInfo:
    from app.scan.lyrics_recognizer import load_lyrics
    return load_lyrics(path)


# ---------------------------------------------------------------------------
# 语言标记解析（纯函数）
# ---------------------------------------------------------------------------
def test_split_language_tag_bracket_forms():
    assert split_language_tag("歌名 (中文)") == ("歌名", "中文", "")
    assert split_language_tag("歌名（日語）") == ("歌名", "日语", "")
    assert split_language_tag("歌名 [JP]") == ("歌名", "日语", "")
    assert split_language_tag("歌名.ja") == ("歌名", "日语", "")


def test_split_language_tag_dash_form():
    assert split_language_tag("歌名 - 罗马音") == ("歌名", "罗马音", "")
    assert split_language_tag("01 - 歌名 - 伴奏") == ("01 - 歌名", "", "伴奏")


def test_split_language_tag_no_marker():
    assert split_language_tag("歌名 (1)") == ("歌名 (1)", "", "")
    assert split_language_tag("歌名") == ("歌名", "", "")
    # 曲号前缀不是标记
    assert split_language_tag("01 - 歌名") == ("01 - 歌名", "", "")


def test_split_language_tag_normalizes_variants():
    assert split_language_tag("歌名 (Off Vocal)")[2] == "伴奏"
    assert split_language_tag("歌名 (Instrumental)")[2] == "伴奏"
    assert split_language_tag("歌名 (中英)")[1] == "双语"


# ---------------------------------------------------------------------------
# 绑定：无标记行为完全不变（红线锁定）
# ---------------------------------------------------------------------------
def test_second_unmarked_lyrics_still_pending(tmp_path):
    """无标记第二份（去曲号后同名）→ 仍转待关联（绝不猜）。"""
    audio = tmp_path / "歌名.wav"
    make_wav(audio, seconds=0.2)
    a = _lrc(tmp_path / "歌名.lrc")
    b = _lrc(tmp_path / "01 - 歌名.lrc")
    cand = _cand(audio, "歌名")
    bindings = match_lyrics_in_dir([_info(a), _info(b)], [cand])
    bound = [x for x in bindings if x.candidate is not None]
    assert len(bound) == 1
    assert any(x.claimed_by for x in bindings), "无标记第二份应标 claimed_by"


def test_plain_lyrics_binds_first(tmp_path):
    """未带标记的歌词优先占用绑定（语言版不挤占主歌词）。"""
    audio = tmp_path / "歌名.wav"
    make_wav(audio, seconds=0.2)
    zh = _lrc(tmp_path / "歌名 (中文).lrc")
    plain = _lrc(tmp_path / "歌名.lrc")
    cand = _cand(audio, "歌名")
    bindings = {Path(b.info.path).name: b
                for b in match_lyrics_in_dir([_info(zh), _info(plain)], [cand])}
    assert bindings["歌名.lrc"].candidate is cand
    assert bindings["歌名.lrc"].level == 1


# ---------------------------------------------------------------------------
# 绑定：带显式标记 → 追加绑定同曲
# ---------------------------------------------------------------------------
def test_language_marked_lyrics_binds_same_track(tmp_path):
    """`歌名 (中文).lrc` + `歌名.lrc` → 两份都绑到同一曲目。"""
    audio = tmp_path / "歌名.wav"
    make_wav(audio, seconds=0.2)
    plain = _lrc(tmp_path / "歌名.lrc")
    zh = _lrc(tmp_path / "歌名 (中文).lrc")
    cand = _cand(audio, "歌名")
    bindings = match_lyrics_in_dir([_info(plain), _info(zh)], [cand])
    assert all(b.candidate is cand for b in bindings), "多语种歌词应同时绑定"
    zh_binding = next(b for b in bindings if "中文" in Path(b.info.path).stem)
    assert zh_binding.language == "中文"
    assert any("显式" in e for e in zh_binding.evidence)


def test_variant_marked_lyrics_binds_same_track(tmp_path):
    """`歌名 (伴奏).lrc` → 变体标记，追加绑定。"""
    audio = tmp_path / "歌名.wav"
    make_wav(audio, seconds=0.2)
    plain = _lrc(tmp_path / "歌名.lrc")
    inst = _lrc(tmp_path / "歌名 (伴奏).lrc")
    cand = _cand(audio, "歌名")
    bindings = match_lyrics_in_dir([_info(plain), _info(inst)], [cand])
    assert all(b.candidate is cand for b in bindings)
    inst_b = next(b for b in bindings if "伴奏" in Path(b.info.path).stem)
    assert inst_b.variant == "伴奏"


def test_marked_lyrics_alone_still_binds(tmp_path):
    """只有一份带标记的歌词 → 正常绑定（不因为没有无标记版就落到待关联）。"""
    audio = tmp_path / "歌名.wav"
    make_wav(audio, seconds=0.2)
    zh = _lrc(tmp_path / "歌名 (中文).lrc")
    cand = _cand(audio, "歌名")
    bindings = match_lyrics_in_dir([_info(zh)], [cand])
    assert bindings[0].candidate is cand
    assert bindings[0].language == "中文"


def test_three_variants_all_bind(tmp_path):
    """原版 + 中文 + 伴奏 → 三份都绑定，标记各自保留。"""
    audio = tmp_path / "歌名.wav"
    make_wav(audio, seconds=0.2)
    paths = [_lrc(tmp_path / "歌名.lrc"),
             _lrc(tmp_path / "歌名 (中文).lrc"),
             _lrc(tmp_path / "歌名 (伴奏).lrc")]
    cand = _cand(audio, "歌名")
    bindings = match_lyrics_in_dir([_info(p) for p in paths], [cand])
    assert len(bindings) == 3 and all(b.candidate is cand for b in bindings)


def test_marked_base_not_matching_track_stays_pending(tmp_path):
    """标记版基础名不匹配任何曲目 → 仍待关联（不瞎绑）。"""
    audio = tmp_path / "歌名.wav"
    make_wav(audio, seconds=0.2)
    stray = _lrc(tmp_path / "别的歌 (中文).lrc")
    cand = _cand(audio, "歌名")
    bindings = match_lyrics_in_dir([_info(stray)], [cand])
    assert bindings[0].candidate is None and not bindings[0].claimed_by


# ---------------------------------------------------------------------------
# 扫描链路：语言字段落库 + 随歌移动不覆盖
# ---------------------------------------------------------------------------
def test_scanner_records_language_field(tmp_path):
    """扫描落库：attachment.lyrics_language 有值，且默认勾选。"""
    src = tmp_path / "src"
    src.mkdir(parents=True)
    make_wav(src / "歌名.wav", seconds=0.2,
             tags={"title": "歌名", "artist": "歌手", "album": "专辑", "track": 1})
    _lrc(src / "歌名.lrc", "歌名")
    _lrc(src / "歌名 (中文).lrc", "歌名")
    outcome = scan(src)
    track = [u for u in outcome.units if u.is_track][0]
    lyrics = [a for a in track.attachments if a.get("role") == "lyrics"]
    assert len(lyrics) == 2, "两份歌词都应随歌曲关联"
    langs = {a.get("lyrics_language", "") for a in lyrics}
    assert "中文" in langs
    assert all(a.get("selected") for a in lyrics), "自动关联默认勾选"


def test_multi_lyrics_move_without_overwrite(tmp_path):
    """多语种歌词随歌移动：目标同名不覆盖（_unique 改名）。"""
    from app.domain.models import Unit, UnitKind
    from app.operations.executor import Executor
    from app.planning.plan import PlanBuilder, PlanOptions

    src = tmp_path / "src"
    src.mkdir(parents=True)
    make_wav(src / "歌名.wav", seconds=0.2,
             tags={"title": "歌名", "artist": "歌手", "album": "专辑", "track": 1})
    _lrc(src / "歌名.lrc", "歌名")
    _lrc(src / "歌名 (中文).lrc", "歌名")
    outcome = scan(src)
    track = [u for u in outcome.units if u.is_track][0]
    track.checked = True
    plan = PlanBuilder(PlanOptions(target_root=str(tmp_path / "target"))).build(
        [track], source_roots=[str(src)])
    item = plan.items[0]
    Executor(tmp_path / "history").execute(plan)
    target_dir = Path(item.target).parent
    assert (target_dir / "歌名.lrc").is_file()
    assert (target_dir / "歌名 (中文).lrc").is_file(), "多语种歌词一并随歌移动"


# ---------------------------------------------------------------------------
# 封面角色配对
# ---------------------------------------------------------------------------
def _role_dir(tmp_path: Path) -> Path:
    """独立子目录：避免 pytest 临时目录名含 cover/back 等词干扰父目录匹配。"""
    d = tmp_path / "roles"
    d.mkdir(parents=True, exist_ok=True)
    return d


def test_cover_role_front_back_inner_disc_obi(tmp_path):
    d = _role_dir(tmp_path)
    assert cover_role(d / "cover.jpg") == "front"
    assert cover_role(d / "表紙.jpg") == "front"
    assert cover_role(d / "back.jpg") == "back"
    assert cover_role(d / "封底.jpg") == "back"
    assert cover_role(d / "booklet_03.jpg") == "inner"
    assert cover_role(d / "内页1.jpg") == "inner"
    assert cover_role(d / "disc.png") == "disc"
    assert cover_role(d / "レーベル.jpg") == "disc"
    assert cover_role(d / "obi.jpg") == "obi"
    assert cover_role(d / "侧标.jpg") == "obi"


def test_cover_role_unknown_and_non_image(tmp_path):
    d = _role_dir(tmp_path)
    assert cover_role(d / "DSC00001.jpg") == ""
    assert cover_role(d / "track01.flac") == ""


def test_role_enum_unchanged_backward_compat(tmp_path):
    """回归锁定：classify 的 role 枚举不变（cover_role 只是附加标注）。"""
    d = _role_dir(tmp_path)
    assert classify(d / "cover.jpg") == "cover"
    assert classify(d / "back.jpg") == "scans"   # SCAN_HINTS 含 back（既有语义）
    assert classify(d / "scan01.jpg") == "scans"


def test_album_attachments_have_cover_role(tmp_path):
    """整夹附件落库：cover_role 标注，role 仍是既有枚举值。"""
    from app.scan.attachments import album_attachments
    d = tmp_path / "专辑"
    d.mkdir(parents=True)
    for name in ("cover.jpg", "back.jpg", "booklet_01.jpg", "obi.png"):
        (d / name).write_bytes(b"img")
    atts = {Path(a.path).name: a for a in album_attachments(d)}
    assert atts["cover.jpg"].cover_role == "front"
    assert atts["back.jpg"].cover_role == "back"
    assert atts["booklet_01.jpg"].cover_role == "inner"
    assert atts["obi.png"].cover_role == "obi"
    assert all(atts[n].role in ("cover", "scans") for n in atts)


def test_old_state_attachment_compat():
    """旧 state.json 的附件（无新字段）可加载。"""
    from app.domain.models import Attachment
    att = Attachment.from_dict({"path": "X:/a.jpg", "role": "cover"})
    assert att.cover_role == "" and att.lyrics_language == ""


# ---------------------------------------------------------------------------
# 详情面板徽章（离屏）
# ---------------------------------------------------------------------------
pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402


def test_detail_shows_cover_role_and_language(tmp_path, qapp):
    """详情附件区显示细分角色与歌词语言（只读标注）。"""
    from app.domain.models import SourceRoot
    from app.ui.detail import DetailPanel
    src = tmp_path / "src"
    d = src / "专辑"
    d.mkdir(parents=True)
    for n in (1, 2, 3):
        make_wav(d / f"0{n}.wav", seconds=0.2,
                 tags={"title": f"曲{n}", "artist": "歌手", "album": "专辑",
                       "album_artist": "歌手", "track": n})
    (d / "cover.jpg").write_bytes(b"img")
    (d / "back.jpg").write_bytes(b"img")
    _lrc(d / "01 (中文).lrc", "曲1")
    outcome = Scanner().scan_source(SourceRoot(path=str(src)))
    album = [u for u in outcome.units if u.is_album][0]
    panel = DetailPanel()
    panel.set_theme("light")
    panel.set_unit(album)
    labels = [a for a in album.attachments if Path(a["path"]).name == "back.jpg"]
    assert labels and labels[0].get("cover_role") == "back"
    # 角色标签覆盖细分（back.jpg 既有 role= scans → “扫描图 · 封底”）
    assert "封底" in panel._role_label(labels[0])


@pytest.fixture
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app
