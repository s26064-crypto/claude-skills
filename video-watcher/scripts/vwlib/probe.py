"""영상 파일의 기본 정보를 읽고, 깨진 패킷을 건너뛰며 디코딩하는 도우미를 둔다."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import av


class VideoError(Exception):
    """사용자에게 그대로 보여줄 수 있는 영상 처리 오류."""


@dataclass
class DecodeStats:
    frames: int = 0   # 디코딩한 프레임 수
    skipped: int = 0  # 깨져서 건너뛴 패킷 수


def decode_packet(packet, stats: DecodeStats | None = None) -> list:
    """패킷 하나를 디코딩한다. 파일 중간이 깨진 패킷은 건너뛰고(빈 목록) 센다."""
    try:
        frames = packet.decode()
    except av.error.InvalidDataError:
        if stats is not None:
            stats.skipped += 1
        return []
    if stats is not None:
        stats.frames += len(frames)
    return frames


@dataclass
class VideoInfo:
    path: Path
    duration: float
    fps: float
    width: int
    height: int
    has_audio: bool
    start_time: float


def _scan_duration(container, v, fps: float, start: float) -> float:
    """머리에 길이가 없는 파일(실시간 녹화 webm 등): 마지막 패킷이 끝나는 시각.
    시각이 없는 패킷만 디코딩해서 프레임 시각을 쓴다. 알 수 없으면 0."""
    tb = float(v.time_base)
    frame_sec = 1 / fps if fps > 0 else 0.0
    end = None
    for packet in container.demux(v):
        ts = packet.pts if packet.pts is not None else packet.dts
        if ts is not None and packet.size:
            e = (ts + packet.duration) * tb if packet.duration else ts * tb + frame_sec
        else:
            times = [f.time for f in decode_packet(packet) if f.time is not None]
            if not times:
                continue
            e = max(times) + frame_sec
        end = e if end is None else max(end, e)
    return 0.0 if end is None else end - start


def probe(path: Path) -> VideoInfo:
    path = Path(path)
    try:
        container = av.open(str(path))
    except Exception as e:
        raise VideoError(f"영상을 열 수 없어요: {path} ({e})") from e
    with container:
        if not container.streams.video:
            raise VideoError(f"영상 트랙이 없는 파일이에요: {path}")
        v = container.streams.video[0]
        if v.duration is not None and v.time_base is not None:
            duration = float(v.duration * v.time_base)
        elif container.duration is not None:
            duration = container.duration / av.time_base
        else:
            duration = 0.0
        start = float(v.start_time * v.time_base) if v.start_time is not None else 0.0
        rate = v.average_rate or v.guessed_rate
        fps = float(rate) if rate else 0.0
        if duration <= 0:
            duration = _scan_duration(container, v, fps, start)
            if duration <= 0:
                raise VideoError(f"영상 길이를 알 수 없어요 (프레임이 없거나 시각 정보가 없어요): {path}")
        width, height = v.codec_context.width, v.codec_context.height
        has_audio = bool(container.streams.audio)
    if _rotation(path) % 180:  # 세로로 돌려 보는 영상(90/270도)은 보이는 가로세로가 바뀐다
        width, height = height, width
    return VideoInfo(path=path, duration=duration, fps=fps, width=width, height=height,
                     has_audio=has_audio, start_time=start)


def _rotation(path: Path) -> int:
    """첫 프레임의 회전(반시계 도, render가 사진을 돌리는 값과 같다). 못 읽으면 0."""
    try:
        with av.open(str(path)) as container:
            vs = container.streams.video[0]
            for packet in container.demux(vs):
                for frame in decode_packet(packet):
                    return int(getattr(frame, "rotation", 0) or 0)
    except av.error.FFmpegError:
        pass
    return 0
