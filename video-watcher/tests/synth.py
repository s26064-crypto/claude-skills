"""테스트용 영상/소리 만들기. PyAV로 인코딩하고, 음성은 Windows TTS를 쓴다."""
from __future__ import annotations

import math
import subprocess
import wave
from fractions import Fraction
from pathlib import Path

import av
import numpy as np
from PIL import Image, ImageDraw, ImageFont

SAMPLE_RATE = 44100
AUDIO_FRAME = 1024


def _font(px: int) -> ImageFont.ImageFont:
    # Pillow에 들어 있는 글꼴만 쓴다. 시스템 글꼴을 쓰면 운영체제마다 시험 영상이 달라진다
    # (Mac은 'Arial.ttf'라 'arial.ttf'로 못 찾는다). 한글은 네모로 그려지지만 테스트는 픽셀 변화만 본다.
    return ImageFont.load_default(size=px)


def _background(t: float, scenes: list) -> tuple[int, int, int]:
    color = scenes[0][1]
    for start, rgb in sorted(scenes, key=lambda s: s[0]):
        if t >= start:
            color = rgb
    return tuple(color)


PAN_PX_PER_SEC = 900  # 빠른 훑기: 1초에 화면 너비보다 더 많이 지나간다


def _stripe_mask(length: int = 4096, seed: int = 7) -> np.ndarray:
    """너비가 16~64px로 제각각인 세로 줄무늬 한 줄 (True = 줄)."""
    rng = np.random.default_rng(seed)
    mask = np.zeros(length, bool)
    x, on = 0, True
    while x < length:
        width = int(rng.integers(16, 65))
        mask[x:x + width] = on
        x, on = x + width, not on
    return mask


_STRIPES = _stripe_mask()


def _box_frac(t: float, box) -> float:
    """상자 위치(0=왼쪽 끝, 1=오른쪽 끝). box는 (시작, 끝) 하나이거나 [(시작, 끝, "ltr"|"rtl")] 목록."""
    if len(box) == 2 and not isinstance(box[0], (tuple, list)):
        b0, b1 = box
        return min(max((t - b0) / (b1 - b0), 0.0), 1.0) if b1 > b0 and t < b1 else 0.0
    segs = sorted(box, key=lambda s: s[0])
    pos = 0.0 if segs[0][2] == "ltr" else 1.0
    for s0, s1, direction in segs:
        a, b = (0.0, 1.0) if direction == "ltr" else (1.0, 0.0)
        if t < s0:
            break
        if t < s1:
            return a + (b - a) * (t - s0) / (s1 - s0)
        pos = b
    return pos


def _dissolved(t: float, scenes: list, dissolves) -> tuple[int, int, int]:
    """dissolves: [(시작, 끝)] 그 구간 동안 시작 직전 색에서 끝 색으로 고르게 바뀐다 (디졸브·페이드)."""
    for start, end in dissolves:
        if start <= t < end:
            a = np.array(_background(start - 1e-6, scenes), float)
            b = np.array(_background(end, scenes), float)
            return tuple(int(round(v)) for v in a + (b - a) * (t - start) / (end - start))
    return _background(t, scenes)


def _wiggle_open(t: float) -> bool:
    """말하는 입처럼 1초에 몇 번씩 불규칙하게 열렸다 닫힌다."""
    return math.sin(2 * math.pi * 4.3 * t) + math.sin(2 * math.pi * 2.1 * t + 1.0) > 0


def _render_frame(t, size, scenes, flashes, box, fonts, pan=(), captions=(), caption_font=None,
                  dissolves=(), wiggle=()) -> np.ndarray:
    w, h = size
    img = Image.new("RGB", size, _dissolved(t, scenes, dissolves))
    for start, end, rgb in pan:
        if start <= t < end:
            # 비스듬한 줄이라 줄마다 위상이 달라서, 세로줄처럼 열 하나가 통째로 색 칸을 옮겨 다니지 않는다
            shift = int(round((t - start) * PAN_PX_PER_SEC))
            arr = np.array(img)
            arr[_STRIPES[(np.arange(w)[None, :] + np.arange(h)[:, None] + shift) % len(_STRIPES)]] = rgb
            img = Image.fromarray(arr)
    draw = ImageDraw.Draw(img)
    for start, end in wiggle:
        if start <= t < end:
            x, y = int(w * 0.3), int(h * 0.35)
            tall = 12 if _wiggle_open(t) else 4
            draw.rectangle([x, y, x + 15, y + tall - 1], fill=(220, 180, 170))
    for start, end, text in captions:
        if start <= t < end:
            draw.text((w // 2, h - h // 8), text, fill=(255, 255, 255), font=caption_font, anchor="mm")
    if box is not None:
        x = int(round(_box_frac(t, box) * (w - 80)))
        y = (h - 80) // 2
        draw.rectangle([x, y, x + 79, y + 79], fill=(255, 255, 255))
    for start, end, text in flashes:
        if start <= t < end:
            draw.text((w // 2, h // 2), text, fill=(255, 255, 255), font=fonts, anchor="mm")
    return np.asarray(img)


def _read_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as wf:
        raw = wf.readframes(wf.getnframes())
        ch, rate = wf.getnchannels(), wf.getframerate()
        data = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    if ch > 1:
        data = data.reshape(-1, ch).mean(axis=1)
    if rate != SAMPLE_RATE and len(data):
        n = int(round(len(data) * SAMPLE_RATE / rate))
        data = np.interp(np.linspace(0, len(data) - 1, n), np.arange(len(data)), data).astype(np.float32)
    return data


def _render_audio(duration: float, beeps, speech) -> np.ndarray:
    total = int(round(duration * SAMPLE_RATE))
    out = np.zeros(total, dtype=np.float32)
    for start, length, hz in beeps:
        i0 = int(round(start * SAMPLE_RATE))
        n = min(int(round(length * SAMPLE_RATE)), total - i0)
        if n > 0:
            out[i0:i0 + n] += 0.5 * np.sin(2 * np.pi * hz * np.arange(n) / SAMPLE_RATE)
    for start, wav_path in speech:
        data = _read_wav(Path(wav_path))
        i0 = int(round(start * SAMPLE_RATE))
        n = min(len(data), total - i0)
        if n > 0:
            out[i0:i0 + n] += data[:n]
    return np.clip(out, -1.0, 1.0)


def make_video(path, *, duration, fps=30, size=(640, 360), scenes=[(0.0, (40, 40, 40))],
               flashes=[], box=None, beeps=[], speech=[], audio=True, video=True,
               start_offset=0.0, pan=[], captions=[], drop=[], rotate=0, phone=False,
               dissolves=[], noise=0.0, caption_px=None, wiggle=[]) -> Path:
    """box: (시작, 끝) 하나면 그 구간에 왼→오로 한 번 가고, [(시작, 끝, "ltr"|"rtl")] 목록이면 구간마다 그 방향으로 움직인다.
    pan: [(시작, 끝, rgb)] 그 구간 동안 rgb 빗금 줄무늬가 화면 전체를 빠르게 가로지른다.
    captions: [(시작, 끝, 글)] 화면 아래쪽 가운데에 작은 글씨(높이의 1/18, 줄바꿈 가능)로 쓴다.
    caption_px: 자막 글씨 크기(px)를 따로 정한다 (가는 한글 자막처럼 더 작게).
    wiggle: [(시작, 끝)] 그 구간 동안 화면 한쪽의 작은 점이 말하는 입처럼 불규칙하게 커졌다 작아졌다 한다.
    drop: [(시작, 끝)] 그 구간의 프레임을 쓰지 않는다 (프레임 사이가 벌어진 VFR 영상).
    rotate: 재생할 때 돌려 보이는 각도(반시계, 휴대폰 세로 영상처럼 회전 정보만 붙인다).
    dissolves: [(시작, 끝)] 그 구간 동안 앞 장면 색에서 다음 장면 색으로 고르게 바뀐다 (검정 장면을 끼우면 페이드).
    noise: 프레임마다 새로 뿌리는 가우스 잡음의 표준편차 (어두운 곳에서 찍은 카메라 잡음).
    phone: 휴대폰 영상처럼 HEVC 10비트 HLG(bt2020)로 쓰고, 시간 단위 1/600에 프레임 간격을 33.3±5ms로 흔든다."""
    path = Path(path)
    container = av.open(str(path), "w")
    vstream = astream = None
    tick = Fraction(1, 600) if phone else Fraction(1, fps)
    if video:
        vstream = container.add_stream("libx265" if phone else "libx264", rate=fps)
        vstream.width, vstream.height = size
        vstream.pix_fmt = "yuv420p10le" if phone else "yuv420p"
        vstream.time_base = tick
        vstream.options = {"preset": "ultrafast", "crf": "23"}
        if phone:
            vstream.codec_context.time_base = tick  # 흔든 시각이 인코더에서 반올림되어 겹치지 않게
            vstream.options = {"preset": "ultrafast", "crf": "26", "x265-params": "log-level=error"}
            cc = vstream.codec_context
            cc.color_primaries, cc.color_trc, cc.colorspace = 9, 18, 9  # bt2020, arib-std-b67(HLG), bt2020nc
        if rotate:
            vstream.set_display_rotation(rotate)
    if audio or not video:
        astream = container.add_stream("aac", rate=SAMPLE_RATE, layout="mono")

    if vstream is not None:
        font = _font(size[1] // 4)
        caption_font = _font(caption_px or size[1] // 18)
        offset_frames = int(round(start_offset * fps))
        jitter = np.random.default_rng(1).choice([-2, -1, 0, 0, 1, 2], int(round(duration * fps)))
        pts = int(round(start_offset / tick))
        for i in range(int(round(duration * fps))):
            if any(a <= i / fps < b for a, b in drop):
                continue
            arr = _render_frame(i / fps, size, scenes, flashes, box, font, pan, captions, caption_font, dissolves, wiggle)
            if noise:
                grain = np.random.default_rng(i).normal(0.0, noise, arr.shape)
                arr = np.clip(arr + grain, 0, 255).astype(np.uint8)
            frame = av.VideoFrame.from_ndarray(arr, format="rgb24").reformat(format=vstream.pix_fmt)
            if phone:
                frame.pts = pts
                pts += 20 + int(jitter[i])  # 1/600초 단위로 평균 33.3ms
            else:
                frame.pts = i + offset_frames
            frame.time_base = tick
            for pkt in vstream.encode(frame):
                container.mux(pkt)
        for pkt in vstream.encode():
            container.mux(pkt)

    if astream is not None:
        samples = _render_audio(duration, beeps, speech)
        offset_samples = int(round(start_offset * SAMPLE_RATE))
        for pos in range(0, len(samples), AUDIO_FRAME):
            chunk = samples[pos:pos + AUDIO_FRAME]
            frame = av.AudioFrame.from_ndarray(chunk.reshape(1, -1), format="flt", layout="mono")
            frame.sample_rate = SAMPLE_RATE
            frame.pts = pos + offset_samples
            frame.time_base = Fraction(1, SAMPLE_RATE)
            for pkt in astream.encode(frame):
                container.mux(pkt)
        for pkt in astream.encode():
            container.mux(pkt)
    container.close()
    return path


def make_live_webm(path, *, duration, fps=30, size=(320, 180), scenes=[(0.0, (40, 40, 40))]) -> Path:
    """실시간 녹화처럼 길이 정보가 없는 webm (matroska live 모드: 머리에 길이와 색인을 쓰지 않는다)."""
    path = Path(path)
    container = av.open(str(path), "w", format="webm", options={"live": "1"})
    stream = container.add_stream("libvpx", rate=fps)
    stream.width, stream.height = size
    stream.pix_fmt = "yuv420p"
    for i in range(int(round(duration * fps))):
        arr = np.zeros((size[1], size[0], 3), np.uint8)
        arr[:] = _background(i / fps, scenes)
        frame = av.VideoFrame.from_ndarray(arr, format="rgb24").reformat(format="yuv420p")
        frame.pts, frame.time_base = i, Fraction(1, fps)
        for pkt in stream.encode(frame):
            container.mux(pkt)
    for pkt in stream.encode():
        container.mux(pkt)
    container.close()
    return path


_TTS_SCRIPT = r"""
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
$s.SelectVoice('Microsoft Heami Desktop')
$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(44100, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)
$s.SetOutputToWaveFile($env:VW_TTS_OUT, $fmt)
$s.Speak($env:VW_TTS_TEXT)
$s.Dispose()
"""


def tts_wav(text: str, path: Path) -> Path | None:
    """Windows TTS(Microsoft Heami)로 wav를 만든다. 실패하면 None."""
    import os
    path = Path(path)
    env = dict(os.environ, VW_TTS_OUT=str(path), VW_TTS_TEXT=text)
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _TTS_SCRIPT],
                           env=env, capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0 or not path.exists() or path.stat().st_size < 1000:
        return None
    return path
