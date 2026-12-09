"""소리를 16kHz 모노로 읽고, 갑자기 커진 순간과 조용한 구간을 찾는다."""
from __future__ import annotations

from dataclasses import dataclass

import av
import numpy as np

from .probe import DecodeStats, VideoInfo, decode_packet

SR = 16000
WIN_SEC = 0.1
LOUD_RISE_DB = 12.0
LOUD_MIN_DB = -35.0
LOUD_BASE_WINDOWS = 10
LOUD_CHAIN_SEC = 0.3
QUIET_DB = -45.0
QUIET_MIN_SEC = 1.0
DB_FLOOR = -90.0
WINDOWS_PER_CHUNK = 100   # RMS를 이만큼씩(10초) 나눠 재서 긴 영상에서도 소리 크기만큼만 더 쓴다


@dataclass
class LoudMoment:
    time: float
    rise_db: float
    after_quiet: bool = False  # 조용하다가 난 소리: 커진 폭이 바닥부터 재져 숫자에 뜻이 없다


@dataclass
class QuietSpan:
    start: float
    end: float


def load_audio(info: VideoInfo, stats: DecodeStats | None = None) -> np.ndarray | None:
    """float32 모노 16kHz. 영상 시작 시각을 0으로 맞춘다. 소리 트랙이 없으면 None.
    깨진 패킷은 건너뛰고 stats에 센다."""
    if not info.has_audio:
        return None
    resampler = av.AudioResampler(format="flt", layout="mono", rate=SR)
    chunks: list[np.ndarray] = []
    first_time: float | None = None
    with av.open(str(info.path)) as container:
        if not container.streams.audio:
            return None
        stream = container.streams.audio[0]
        for packet in container.demux(stream):
            for frame in decode_packet(packet, stats):
                if first_time is None:
                    first_time = float(frame.time) if frame.time is not None else info.start_time
                for out in resampler.resample(frame):
                    chunks.append(out.to_ndarray().reshape(-1))
        for out in resampler.resample(None):
            chunks.append(out.to_ndarray().reshape(-1))
    gap = (first_time or 0.0) - info.start_time
    if gap > 0:  # 소리가 늦게 시작하면 앞을 0으로 채운다 (한 번에 이어 붙여 복사를 한 벌로 줄인다)
        chunks.insert(0, np.zeros(int(round(gap * SR)), np.float32))
    audio = np.concatenate(chunks) if chunks else np.zeros(0, np.float32)  # 'flt'라 이미 float32
    del chunks
    if gap < 0:
        audio = audio[int(round(-gap * SR)):]
    return audio


def _window_db(audio: np.ndarray) -> np.ndarray:
    n = int(SR * WIN_SEC)
    count = len(audio) // n
    if count == 0:
        return np.zeros(0)
    blocks = audio[:count * n].reshape(count, n)  # 복사 없는 보기
    rms = np.empty(count)
    for c0 in range(0, count, WINDOWS_PER_CHUNK):
        part = blocks[c0:c0 + WINDOWS_PER_CHUNK].astype(np.float64)
        rms[c0:c0 + len(part)] = np.sqrt((part ** 2).mean(axis=1))
    return np.maximum(20 * np.log10(rms + 1e-9), DB_FLOOR)


def loudness(audio: np.ndarray) -> tuple[list[LoudMoment], list[QuietSpan]]:
    db = _window_db(audio)
    moments: list[LoudMoment] = []
    last_flag = -1e9
    for i in range(1, len(db)):
        base = float(np.median(db[max(0, i - LOUD_BASE_WINDOWS):i]))
        rise = float(db[i]) - base
        if rise < LOUD_RISE_DB or db[i] < LOUD_MIN_DB:
            continue
        t = i * WIN_SEC
        if t - last_flag > LOUD_CHAIN_SEC + 1e-6:
            moments.append(LoudMoment(round(t, 2), round(rise, 1), after_quiet=base < QUIET_DB))
        last_flag = t

    quiet: list[QuietSpan] = []
    need = int(round(QUIET_MIN_SEC / WIN_SEC))
    i = 0
    while i < len(db):
        if db[i] < QUIET_DB:
            j = i
            while j < len(db) and db[j] < QUIET_DB:
                j += 1
            if j - i >= need:
                quiet.append(QuietSpan(round(i * WIN_SEC, 2), round(j * WIN_SEC, 2)))
            i = j
        else:
            i += 1
    return moments, quiet
