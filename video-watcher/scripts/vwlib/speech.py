"""faster-whisper로 대사를 받아 적고, 여유 메모리에 맞춰 모델을 고른다."""
from __future__ import annotations

import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np

GB = 1024 ** 3
MEMINFO = Path("/proc/meminfo")
DEFAULT_FREE_GB = 4.0
TINY_BELOW_GB = 1.5
BASE_BELOW_GB = 3.0
LONG_VIDEO_SEC = 1800
SECONDS_PER_SEC = {"tiny": 0.05, "base": 0.1, "small": 0.25}


@dataclass
class Word:
    start: float
    end: float
    text: str


@dataclass
class Line:
    start: float
    end: float
    text: str
    words: list[Word]


def free_memory_gb() -> float | None:
    """지금 쓸 수 있는 물리 메모리(GB). 알 수 없으면 None."""
    try:
        if sys.platform == "win32":
            import ctypes

            class _Status(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            st = _Status()
            st.dwLength = ctypes.sizeof(_Status)
            if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
                return None
            return st.ullAvailPhys / GB
        if sys.platform == "darwin":
            out = subprocess.run(["vm_stat"], capture_output=True, text=True, timeout=5).stdout
            return _mac_available(out)
        if sys.platform.startswith("linux"):
            avail = _linux_available(MEMINFO.read_text())
            if avail is not None:
                return avail
        # MemAvailable이 없는 옛 Linux와 그 밖의 Unix: 완전히 빈 메모리만 센다.
        return os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") / GB
    except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
        return None


def _linux_available(meminfo: str) -> float | None:
    """MemAvailable: 빈 메모리에 비울 수 있는 캐시까지 더한, 커널이 계산한 값."""
    m = re.search(r"^MemAvailable:\s+(\d+) kB", meminfo, re.M)
    return int(m.group(1)) * 1024 / GB if m else None


def _mac_available(vm_stat: str) -> float | None:
    """빈 쪽(free·speculative)에 바로 비울 수 있는 쪽(inactive)을 더한다."""
    size = re.search(r"page size of (\d+) bytes", vm_stat)
    pages = re.findall(r"^Pages (?:free|speculative|inactive):\s+(\d+)\.", vm_stat, re.M)
    if not size or len(pages) != 3:
        return None
    return sum(int(p) for p in pages) * int(size.group(1)) / GB


def choose_model(duration: float, free_gb: float | None) -> str:
    free = DEFAULT_FREE_GB if free_gb is None else free_gb
    if free < TINY_BELOW_GB:
        return "tiny"
    if free < BASE_BELOW_GB or duration > LONG_VIDEO_SEC:
        return "base"
    return "small"


def estimate_seconds(duration: float, model: str) -> float:
    return duration * SECONDS_PER_SEC[model]


def transcribe(audio: np.ndarray, model: str, cache: Path) -> list[Line]:
    # Windows에서 huggingface_hub가 심볼릭 링크 경고를 찍는 것을 막는다.
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
    from faster_whisper import WhisperModel

    whisper = WhisperModel(model, device="cpu", compute_type="int8",
                           download_root=str(Path(cache) / "whisper"))
    segments, _info = whisper.transcribe(audio, vad_filter=True, word_timestamps=True)
    lines: list[Line] = []
    for seg in segments:
        words = [Word(float(w.start), float(w.end), w.word.strip()) for w in (seg.words or [])]
        lines.append(Line(float(seg.start), float(seg.end), seg.text.strip(), words))
    return lines
