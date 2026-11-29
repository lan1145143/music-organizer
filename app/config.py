"""设置持久化（settings.json，原子写入）。"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any

DEFAULT_ACCENT = "#3B6EA5"


@dataclass
class BackgroundConfig:
    image: str = ""          # 复制到 data/backgrounds 后的文件名
    display: str = "fill"    # fill | fit | stretch
    align: str = "center"    # center | top-left | top | ... | bottom-right
    intensity: float = 0.55  # 背景图不透明度
    mask: float = 0.35       # 主题色遮罩深浅
    panel_opacity: float = 0.90  # 内容面板透明度


@dataclass
class Settings:
    target_dir: str = ""
    mode: str = "move"                  # move | copy
    # template（A/B 目录模板）已随两级目录规范冻结退役（AGENTS.md §3）：
    # `艺术家/年份 - 专辑名/` 为唯一规范。字段仅为兼容旧 settings.json 保留，
    # 不再被任何代码消费（Phase 2a）。
    template: str = "A"
    theme: str = "light"                # light | dark | paper
    accent: str = DEFAULT_ACCENT
    background: BackgroundConfig = field(default_factory=BackgroundConfig)
    window_geometry: str = ""
    splitter_sizes: list[int] = field(default_factory=lambda: [260, 720, 360])
    track_digits: int = 2
    verify_hash: bool = True            # 跨盘移动/复制校验哈希
    # Phase 4B 联网识别（默认关；代理留空直连；一键离线运行中掐断全部请求）
    online_enabled: bool = False
    online_proxy: str = ""
    online_offline: bool = False

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Settings":
        bg = BackgroundConfig(**{k: v for k, v in (data.get("background") or {}).items()
                                 if k in BackgroundConfig.__dataclass_fields__})
        # 旧版 settings.json 可能带已废除的键（rules 策略开关、history_retention、
        # confirm_before_run、workspace_dir_override）：直接忽略，避免未知键报错
        fields = {k: v for k, v in data.items()
                  if k in cls.__dataclass_fields__ and k != "background"}
        obj = cls(**fields)
        obj.background = bg
        return obj

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        return data


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class SettingsStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.settings = self.load()

    def load(self) -> Settings:
        if not self.path.is_file():
            return Settings()
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return Settings.from_dict(data)
        except (OSError, ValueError):
            # 损坏时保留原文件另存，避免覆盖用户数据
            try:
                self.path.replace(self.path.with_suffix(".corrupt.json"))
            except OSError:
                pass
            return Settings()

    def save(self, settings: Settings | None = None) -> None:
        if settings is not None:
            self.settings = settings
        atomic_write_text(self.path, json.dumps(self.settings.to_dict(), ensure_ascii=False, indent=2))
