"""고른 순간의 사진을 뽑고, 시간을 새기고, 모음판으로 묶는다."""
from __future__ import annotations

import av
from PIL import Image, ImageDraw, ImageFont

from .probe import DecodeStats, VideoInfo, decode_packet

SEEK_THRESHOLD_SEC = 2.0
EPS = 0.001


def fmt_time(t: float, decimals: int = 1) -> str:
    unit = 10 ** decimals
    total = round(max(t, 0.0) * unit)
    frac = total % unit
    secs = total // unit
    h, rem = divmod(secs, 3600)
    m, s = divmod(rem, 60)
    tail = f"{s:02d}.{frac:0{decimals}d}" if decimals else f"{s:02d}"
    return f"{h}:{m:02d}:{tail}" if h else f"{m}:{tail}"


def _image(frame) -> Image.Image:
    img = frame.to_image()
    rot = getattr(frame, "rotation", 0) or 0
    return img.rotate(rot, expand=True) if rot else img


def _frames(container, vs, start: float, stats: DecodeStats | None):
    """지금 위치부터 디코딩한 프레임을 (영상 시작 기준 시각, 프레임)으로. 깨진 패킷은 건너뛴다."""
    for packet in container.demux(vs):
        for frame in decode_packet(packet, stats):
            if frame.time is not None:
                yield frame.time - start, frame


def grab_frames(info: VideoInfo, times: list[float],
                stats: DecodeStats | None = None) -> list[tuple[float, Image.Image]]:
    """요청 시각마다(시각순) 그 시각 이후 첫 프레임을 (영상 시작 기준 시각, 사진)으로 돌려준다.
    첫 요청 앞의 키프레임부터 풀고, 다음 요청이 마지막으로 푼 프레임보다 SEEK_THRESHOLD_SEC 넘게 뒤에
    있을 때만 다시 찾아간다. 영상 끝을 넘은 요청은 영상의 마지막 프레임으로 채운다."""
    want = sorted(times)
    out: list[tuple[float, Image.Image]] = []
    if not want:
        return out
    with av.open(str(info.path)) as container:
        vs = container.streams.video[0]
        tb = float(vs.time_base)
        frames = None
        last = None    # 가장 나중에 디코딩한 (시각, 프레임)
        ended = False  # 영상 끝까지 디코딩했다
        for target in want:
            far = last is None or target - last[0] > SEEK_THRESHOLD_SEC
            if not ended and (last is None or last[0] < target - EPS):
                if frames is None or far:
                    if frames is not None:
                        frames.close()
                    container.seek(int((target + info.start_time) / tb), backward=True, stream=vs)
                    frames = _frames(container, vs, info.start_time, stats)
                for last in frames:
                    if last[0] >= target - EPS:
                        break
                else:
                    ended = True
            if last is not None:
                out.append((last[0], _image(last[1])))
    return out


def fit(img: Image.Image, max_side: int) -> Image.Image:
    w, h = img.size
    scale = max_side / max(w, h)
    if scale >= 1:
        return img.copy()
    return img.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.LANCZOS)


def stamp(img: Image.Image, t: float) -> Image.Image:
    draw = ImageDraw.Draw(img)
    font = ImageFont.load_default(size=max(16, img.height // 18))
    text = fmt_time(t, 2)
    l, top, r, b = draw.textbbox((0, 0), text, font=font)
    draw.rectangle((0, 0, r - l + 8, b - top + 8), fill=(0, 0, 0))
    draw.text((4 - l, 4 - top), text, fill=(255, 255, 255), font=font)
    return img


def make_sheet(frames: list[tuple[float, Image.Image]], cols: int = 3, tile: int = 320) -> Image.Image:
    tiles = [stamp(fit(img.convert("RGB"), tile), t) for t, img in frames]
    cw, ch = tiles[0].size
    rows = -(-len(tiles) // cols)
    sheet = Image.new("RGB", (cols * cw, rows * ch), (0, 0, 0))
    for i, im in enumerate(tiles):
        sheet.paste(im, ((i % cols) * cw, (i // cols) * ch))
    return sheet
