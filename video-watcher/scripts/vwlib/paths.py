"""경로와 표준 입출력 설정. 표준 라이브러리만 쓴다 (setup_env.py가 가져다 쓴다)."""
from __future__ import annotations

import hashlib
import os
import re
import sys
import tempfile
from pathlib import Path


def cache_root() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    if base:
        return Path(base) / "video-watcher"
    return Path.home() / ".cache" / "video-watcher"


def out_root() -> Path:
    """영상별 결과 폴더가 모이는 곳. VW_OUT_ROOT가 있으면 그곳 (테스트가 %TEMP%를 어지럽히지 않게)."""
    env = os.environ.get("VW_OUT_ROOT")
    return Path(env) if env else Path(tempfile.gettempdir()) / "video-watcher"


def out_dir_for(video: Path) -> Path:
    video = Path(video)
    st = video.stat()
    key = f"{video.resolve()}|{st.st_size}|{st.st_mtime_ns}"
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:8]
    name = re.sub(r"\W", "_", video.stem)[:30]
    return out_root() / f"{name}-{digest}"


def utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
