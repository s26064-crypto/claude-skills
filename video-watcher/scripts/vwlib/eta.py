"""overview가 얼마나 걸릴지 어림한다. 아래 값은 한 PC에서 단계별로 잰 값이고,
화면 훑기(움직임 + 사진)와 소리는 이 PC에서 실제로 걸린 시간을 단계마다 배워 맞춘다 (speed.json)."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path

from . import speech as speech_mod
from .motion import AnalysisPlan
from .paths import cache_root
from .picker import image_budget
from .probe import VideoInfo

STARTUP_SEC = 1.5            # 파이썬·라이브러리를 띄우고 YAMNet을 여는 시간
FRAME_MS = (0.3, 1.5)        # 프레임 하나를 풀고 비교: 0.3ms + 1.5ms × 백만 화소
PHOTO_TARGET_FACTOR = 1.4    # 사진 예산보다 실제로 뽑는 프레임 수 (모음판 칸 포함)
PHOTO_SEEK_SEC = 2.5         # 사진마다 앞 키프레임부터 푸는 평균 길이 (키프레임 간격의 반쯤)
KEYFRAME_SEC = 2.0           # 키프레임만 보는 긴 영상의 키프레임 간격 (짧게 잡아 넉넉히)
KEYFRAME_MS = (10.0, 12.0)   # 키프레임 하나: 10ms + 12ms × 백만 화소 (사이 패킷 읽기 포함)
AUDIO_MS_PER_SEC = 30.0      # 소리 1초: 읽기 + 크기 + YAMNet
WHISPER_LOAD_SEC = 3.0       # whisper 모델 열기

LEARN_MIN_SEC = 2.0          # 단계 어림값이 이보다 짧으면 배우지 않는다 (여는 시간 같은 고정 비용이 대부분)
LEARN_RATE = 0.5             # 새 실행 쪽으로 얼마나 옮길지 (배수의 로그 눈금에서)
SPEED_RANGE = (0.1, 4.0)     # 한 번 이상했던 실행이 어림값을 터무니없게 만들지 않게 (이 PC 소리는 0.15배)


def speed_file() -> Path:
    env = os.environ.get("VW_SPEED_FILE")  # 테스트가 사용자의 기록을 건드리지 않게
    return Path(env) if env else cache_root() / "speed.json"


def _stored() -> dict:
    try:
        data = json.loads(speed_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _speed(stage: str) -> float | None:
    """배운 배수 (실제 ÷ 어림). 아직 없거나 값이 깨졌으면 None."""
    try:
        v = float(_stored()[stage])
    except (KeyError, TypeError, ValueError):
        return None
    return _clamp(v) if math.isfinite(v) else None


def _learn(stage: str, raw: float, actual: float) -> None:
    """한 단계에 실제로 걸린 시간을 배운다. 기록하지 못해도 분석은 계속한다."""
    if raw < LEARN_MIN_SEC or not actual > 0:
        return
    ratio = _clamp(actual / raw)
    old = _speed(stage)
    new = ratio if old is None else math.exp((1 - LEARN_RATE) * math.log(old) + LEARN_RATE * math.log(ratio))
    data = {k: v for k, v in _stored().items() if k != stage}  # 다른 단계의 기록은 그대로 둔다
    data[stage] = round(new, 4)
    path = speed_file()
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, path)  # 두 분석이 함께 끝나도 반쯤 쓴 파일이 남지 않게
    except OSError:
        tmp.unlink(missing_ok=True)


def _clamp(v: float) -> float:
    return min(max(v, SPEED_RANGE[0]), SPEED_RANGE[1])


def _screen_raw(info: VideoInfo, plan: AnalysisPlan) -> float:
    """배우기 전 화면 훑기 어림값: 움직임 재기 + 사진 뽑기."""
    mp = info.width * info.height / 1e6
    fps = info.fps if info.fps > 0 else 30.0
    frames = info.duration * fps
    frame_sec = (FRAME_MS[0] + FRAME_MS[1] * mp) / 1000
    if plan.keyframes_only:
        motion = info.duration / KEYFRAME_SEC * (KEYFRAME_MS[0] + KEYFRAME_MS[1] * mp) / 1000
    else:
        motion = frames * frame_sec
    photos = PHOTO_TARGET_FACTOR * image_budget(info.duration) * min(PHOTO_SEEK_SEC * fps, frames) * frame_sec
    return motion + photos


def _sound_raw(info: VideoInfo) -> float:
    return info.duration * AUDIO_MS_PER_SEC / 1000 if info.has_audio else 0.0


def screen_seconds(info: VideoInfo, plan: AnalysisPlan) -> float:
    return _screen_raw(info, plan) * (_speed("screen") or 1.0)


def sound_seconds(info: VideoInfo) -> float:
    return _sound_raw(info) * (_speed("sound") or 1.0)


def record_screen(info: VideoInfo, plan: AnalysisPlan, actual: float) -> None:
    _learn("screen", _screen_raw(info, plan), actual)


def record_sound(info: VideoInfo, actual: float) -> None:
    """소리 단계(읽기·크기·YAMNet) 시간. YAMNet을 처음 받는 실행은 부르지 않는다."""
    _learn("sound", _sound_raw(info), actual)


def overview_seconds(info: VideoInfo, plan: AnalysisPlan, whisper_model: str | None) -> float:
    """whisper_model: overview 안에서 대사를 받아 적을 모델 (안 받으면 None)."""
    speech = speech_mod.estimate_seconds(info.duration, whisper_model) + WHISPER_LOAD_SEC if whisper_model else 0.0
    return STARTUP_SEC + screen_seconds(info, plan) + sound_seconds(info) + speech
