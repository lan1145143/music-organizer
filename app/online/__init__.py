"""联网识别底座（Phase 4B）：限流客户端 + 三态缓存 + 只读证据网关。

红线：全程只读——绝不写音频标签、绝不移动文件；结果只进
Unit.online_evidence / messages；离线默认关闭，一键离线可即时掐断。
"""

from .bg_client import BangumiClient
from .cache import SQLiteCache
from .gateway import OnlineGateway, coverage, normalize_name, track_hit
from .mb_client import MusicBrainzClient
from .transport import (DEFAULT_UA, OnlineDisabled, RateLimiter, Transport,
                        TransportError)

__all__ = [
    "BangumiClient", "MusicBrainzClient", "OnlineGateway", "SQLiteCache",
    "Transport", "TransportError", "OnlineDisabled", "RateLimiter",
    "DEFAULT_UA", "coverage", "normalize_name", "track_hit",
]
