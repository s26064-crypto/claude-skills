"""화면이 얼마나 바뀌는지 재고, 장면 경계와 잠깐 나타난 변화를 찾는다."""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import av
import numpy as np
from av.video.reformatter import VideoReformatter

from .probe import DecodeStats, VideoInfo, decode_packet

BIN_SEC = 0.25
THUMB_W, THUMB_H = 64, 36
THUMB_INTERP = "AREA"     # 회색 썸네일 축소 방식. 매 프레임이라 BILINEAR보다 빠른 AREA (720p 1.2 vs 2.3ms)
TEXT_W, TEXT_H = 256, 144 # 샘플만 이 크기로도 줄여 본다. 높이의 1/18 자막이 64×36에서는 2px라 다른 글끼리 같은 회색이 된다

CUT_GLOBAL = 0.10         # 이 이상이면 키프레임과 상관없이 장면 전환 후보
CUT_GLOBAL_KEY = 0.05     # 키프레임이 근처에 있으면 이 이상부터 장면 전환 후보
CUT_HIST = 0.35           # 후보가 색 분포까지 이만큼 바뀌면 장면 전환
CUT_HIST_ALONE = 0.6      # 밝기가 그대로여도 색 분포가 이만큼 혼자 튀면 장면 전환 (같은 밝기의 다른 색 화면)
DISSOLVE_GAP_SEC = 1.0    # 색만 튄 경계가 이 간격 안에 거듭 나오고
STILL_GLOBAL = 0.002      # 그 사이 화면 변화가 늘 이보다 컸으면(멈춘 적 없으면) 디졸브 하나로 묶는다
# (채도 높은 세로 줄무늬가 빠르게 지나가면 0.33~0.52가 나와 잘못 자를 수 있다. 실제 영상의 움직임은
#  0.13~0.16, 진짜 경계는 0.19까지 내려가므로 이 값을 둔다)
CUT_ISOLATION = 2.0       # 또는 앞뒤 샘플 변화의 이 배 이상으로 혼자 튀면 장면 전환 (빠른 움직임과 구분)
MIN_SCENE_SEC = 0.1
EVENT_LOCAL = 0.08
EVENT_QUIET = 0.02        # 이 이상이 이어지면 "움직임 중"
EVENT_MAX_RUN_SEC = 0.3
EVENT_MERGE_SEC = 0.2
SMALL_FINE = 0.06         # 4×4px 칸(16×9 격자) 하나가 이만큼 바뀌면 작은 변화 (자막, 숫자)
SMALL_TEXT = 0.12         # 또는 256×144의 4×4px 칸 하나가 이만큼 바뀌면 (자막 바뀜 0.16~0.35, 잡음 σ20도 0.04 아래)
TEXT_QUIET = 0.06         # 다른 샘플에서 이만큼 바뀐 칸은 "움직이는 칸"이다
TEXT_STILL_SEC = 0.5      # 앞뒤 이 시간 안에 움직인 칸은 빼고 본다 (말하는 입·깜빡이는 눈은 쉬지 않고 바뀐다)
FLICKER_KEEP = 0.5        # 샘플 사이 최대 변화의 이 비율도 다음 샘플에 안 남으면 "잠깐 나타남"
HIST_BITS = 3             # 색 분포: 채널마다 3비트 → 512칸
HINT_FACTOR_MEDIAN = 4
HINT_FACTOR_NEIGHBOR = 2
HINT_LOCAL = 0.05
HINT_MERGE_SEC = 0.5


@dataclass
class AnalysisPlan:
    sample_fps: float
    keyframes_only: bool


def analysis_plan(duration: float, native_fps: float) -> AnalysisPlan:
    if duration <= 300:
        return AnalysisPlan(min(native_fps, 10), False)
    if duration <= 1200:
        return AnalysisPlan(min(native_fps, 4), False)
    return AnalysisPlan(0, True)


@dataclass
class MotionTrack:
    times: np.ndarray
    global_diff: np.ndarray
    local_diff: np.ndarray
    thumbs: np.ndarray
    packet_bins: np.ndarray
    keyframe_times: list[float] = field(default_factory=list)
    fine_diff: np.ndarray | None = None      # 16×9 칸(4×4px) 칸 평균 차이의 최댓값
    hist_diff: np.ndarray | None = None      # 512칸 색 분포의 ½·L1 차이
    between_peak: np.ndarray | None = None   # 앞 샘플 뒤~이 샘플까지 이웃 프레임 사이 16×9 칸 차이의 최댓값
    between_time: np.ndarray | None = None   # 그 사이 앞 샘플과 가장 달랐던 프레임의 시각 (없으면 NaN)
    text_diff: np.ndarray | None = None      # 256×144 4×4px 칸 차이 중 앞뒤 TEXT_STILL_SEC 동안 가만했던 칸의 최댓값
    keyframes_only: bool = False
    skipped: int = 0                         # 깨져서 건너뛴 패킷 수

    def __post_init__(self) -> None:
        n = len(self.times)  # 손으로 만든 트랙은 새 값 없이 만들 수 있다: 변화 없음으로 채운다
        for name in ("fine_diff", "hist_diff", "between_peak", "text_diff"):
            if getattr(self, name) is None:
                setattr(self, name, np.zeros(n))
        if self.between_time is None:
            self.between_time = np.full(n, np.nan)


@dataclass
class Scene:
    start: float
    end: float
    cut_strength: float


def _cell_max(d: np.ndarray, rows: int, cols: int) -> np.ndarray:
    """(n, H, W) 차이를 rows×cols 칸으로 나눠, 프레임마다 칸 평균의 최댓값."""
    n = len(d)
    cells = d.reshape(n, rows, THUMB_H // rows, cols, THUMB_W // cols).mean(axis=(2, 4))
    return cells.reshape(n, -1).max(axis=1)


def _text_cells(prev: np.ndarray | None, cur: np.ndarray) -> np.ndarray:
    """256×144 회색 두 장의 4×4px 칸 평균 차이 (0~255, uint8). 앞 장이 없으면 0."""
    if prev is None:
        return np.zeros((TEXT_H // 4, TEXT_W // 4), np.uint8)
    d = np.abs(cur.astype(np.int16) - prev.astype(np.int16))
    return np.rint(d.reshape(TEXT_H // 4, 4, TEXT_W // 4, 4).mean(axis=(1, 3))).astype(np.uint8)


def still_cell_steps(times: np.ndarray, cells: np.ndarray) -> np.ndarray:
    """샘플마다, 앞뒤 TEXT_STILL_SEC 안의 다른 샘플에서는 가만했던 칸만 본 가장 큰 변화 (0~1).
    자막은 한 번 바뀌고 머무르지만, 말하는 입처럼 움직이는 곳은 가까운 샘플에서도 또 바뀐다."""
    n = len(times)
    if n == 0:
        return np.zeros(0)
    moved = cells >= round(TEXT_QUIET * 255)
    busy = np.zeros_like(moved)
    for k in range(1, n):
        idx = np.nonzero(times[k:] - times[:-k] <= TEXT_STILL_SEC + 1e-6)[0]
        if not len(idx):
            break  # 시각이 오름차순이라 더 먼 샘플도 창 밖이다
        busy[idx] |= moved[idx + k]
        busy[idx + k] |= moved[idx]
    return np.where(busy, 0, cells).reshape(n, -1).max(axis=1) / 255.0


def cell_diffs(thumbs: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """샘플마다 앞 샘플과의 차이: (전체 평균, 4×4 칸 최댓값, 16×9 칸 최댓값). 첫 샘플은 0."""
    n = len(thumbs)
    g, loc, fine = np.zeros(n), np.zeros(n), np.zeros(n)
    if n > 1:
        d = np.abs(thumbs[1:].astype(np.float32) - thumbs[:-1].astype(np.float32)) / 255.0
        g[1:] = d.mean(axis=(1, 2))
        loc[1:] = _cell_max(d, 4, 4)
        fine[1:] = _cell_max(d, THUMB_H // 4, THUMB_W // 4)
    return g, loc, fine


def _fine(a: np.ndarray, b: np.ndarray) -> float:
    d = np.abs(a.astype(np.float32) - b.astype(np.float32)) / 255.0
    return float(_cell_max(d[None], THUMB_H // 4, THUMB_W // 4)[0])


def _fine_cells(x: np.ndarray) -> np.ndarray:
    """(H, W) → (9, 16, 4, 4): 16×9 칸(4×4px)마다 모은 픽셀."""
    return x.reshape(THUMB_H // 4, 4, THUMB_W // 4, 4).swapaxes(1, 2)


def _colour_hist(rgb: np.ndarray) -> np.ndarray:
    q = (rgb >> (8 - HIST_BITS)).astype(np.int32)
    idx = (q[..., 0] << (2 * HIST_BITS)) | (q[..., 1] << HIST_BITS) | q[..., 2]
    return np.bincount(idx.ravel(), minlength=1 << (3 * HIST_BITS)) / idx.size


def measure_motion(info: VideoInfo, plan: AnalysisPlan) -> MotionTrack:
    times: list[float] = []
    thumbs: list[np.ndarray] = []
    hist_d: list[float] = []
    peaks: list[float] = []
    peak_times: list[float] = []
    keyframes: list[float] = []
    bins: dict[int, int] = {}
    step = 1.0 / plan.sample_fps if plan.sample_fps > 0 else 0.0
    next_t = 0.0
    gray_fmt, rgb_fmt, text_fmt = VideoReformatter(), VideoReformatter(), VideoReformatter()  # 재사용해야 프레임마다 다시 만들지 않는다
    prev_hist = None
    prev_text = None                         # 앞 샘플의 256×144 회색
    text_cells: list[np.ndarray] = []
    prev_frame = None                        # 바로 앞에 디코딩한 프레임의 썸네일 (샘플이 아니어도)
    peak, far, far_t = 0.0, -1.0, math.nan   # 앞 샘플 뒤로 본 프레임들의 기록
    stats = DecodeStats()

    with av.open(str(info.path)) as container:
        stream = container.streams.video[0]
        stream.thread_type = "AUTO"
        if plan.keyframes_only:
            stream.codec_context.skip_frame = "NONKEY"
        tb = float(stream.time_base)
        for packet in container.demux(stream):
            ts = packet.pts if packet.pts is not None else packet.dts
            if ts is not None and packet.size:
                t = ts * tb - info.start_time
                if packet.is_keyframe:
                    keyframes.append(t)
                else:
                    b = max(int(t // BIN_SEC), 0)
                    bins[b] = bins.get(b, 0) + packet.size
            for frame in decode_packet(packet, stats):
                if frame.time is None:
                    continue
                t = frame.time - info.start_time
                thumb = gray_fmt.reformat(frame, width=THUMB_W, height=THUMB_H, format="gray",
                                          interpolation=THUMB_INTERP).to_ndarray()
                if not plan.keyframes_only:
                    if thumbs:  # 첫 샘플 뒤로는 샘플 사이에 지나간 프레임도 본다
                        peak = max(peak, _fine(prev_frame, thumb))
                        away = _fine(thumbs[-1], thumb)
                        if away > far:
                            far, far_t = away, t
                    prev_frame = thumb
                    if t < next_t - 1e-6:
                        continue
                    next_t = max(next_t + step, t + step / 2)  # 프레임이 빈 구간(VFR) 뒤에도 간격을 지킨다
                h = _colour_hist(rgb_fmt.reformat(frame, width=THUMB_W, height=THUMB_H, format="rgb24").to_ndarray())
                if not plan.keyframes_only:  # 키프레임만 보면 샘플이 2초씩 떨어져 "앞뒤로 가만한 칸"을 가릴 수 없다
                    text = text_fmt.reformat(frame, width=TEXT_W, height=TEXT_H, format="gray",
                                             interpolation=THUMB_INTERP).to_ndarray()
                    text_cells.append(_text_cells(prev_text, text))
                    prev_text = text
                hist_d.append(0.0 if prev_hist is None else 0.5 * float(np.abs(h - prev_hist).sum()))
                peaks.append(peak if thumbs else 0.0)
                peak_times.append(far_t if thumbs else math.nan)
                times.append(t)
                thumbs.append(thumb)
                prev_hist = h
                peak, far, far_t = 0.0, -1.0, math.nan

    arr = np.stack(thumbs) if thumbs else np.zeros((0, THUMB_H, THUMB_W), np.uint8)
    g, loc, fine = cell_diffs(arr)
    text_d = still_cell_steps(np.asarray(times), np.stack(text_cells)) if text_cells else None
    n_bins = max(max(bins) + 1 if bins else 0, int(np.ceil(info.duration / BIN_SEC)))
    pb = np.zeros(n_bins)
    for b, size in bins.items():
        pb[b] = size
    return MotionTrack(np.asarray(times), g, loc, arr, pb, sorted(keyframes),
                       fine_diff=fine, hist_diff=np.asarray(hist_d, float),
                       between_peak=np.asarray(peaks, float), between_time=np.asarray(peak_times, float),
                       text_diff=text_d, keyframes_only=plan.keyframes_only, skipped=stats.skipped)


def sample_step(track: MotionTrack) -> float:
    """샘플 간격(초). 샘플이 하나뿐이면 1초로 본다."""
    if len(track.times) > 1:
        return float(np.median(np.diff(track.times)))
    return 1.0


def _dissolves_as_one_cut(idx: list[int], times: np.ndarray, gd: np.ndarray) -> list[tuple[float, float]]:
    """색 분포만 튄 샘플들을 경계로 바꾼다. 단색 화면이 서서히 바뀌는 디졸브는 색이 칸을 넘을 때마다 띄엄띄엄 튀므로,
    DISSOLVE_GAP_SEC 안에 거듭 튀고 그 사이 화면이 멈춘 적 없으면 한 번의 전환으로 묶어 가운데에 경계를 둔다."""
    groups: list[list[int]] = []
    for i in idx:
        if groups:
            j = groups[-1][-1]
            if times[i] - times[j] <= DISSOLVE_GAP_SEC + 1e-6 and np.all(gd[j + 1:i] > STILL_GLOBAL):
                groups[-1].append(i)
                continue
        groups.append([i])
    out = []
    for grp in groups:
        mid = grp[0] if len(grp) == 1 else int(round((grp[0] + grp[-1]) / 2))
        out.append((float(times[mid]), float(max(gd[mid], CUT_GLOBAL))))
    return out


def detect_scenes(track: MotionTrack, duration: float) -> list[Scene]:
    step = sample_step(track)
    keys = np.asarray(track.keyframe_times)
    gd = track.global_diff
    hd = track.hist_diff
    n = len(track.times)
    cuts: list[tuple[float, float]] = []
    colour_only: list[int] = []  # 색 분포만 혼자 튄 샘플
    for i in range(1, n):
        g = gd[i]
        t = float(track.times[i])
        near_key = len(keys) > 0 and bool(np.any(np.abs(keys - t) <= step + 1e-6))
        if g >= CUT_GLOBAL or (g >= CUT_GLOBAL_KEY and near_key):
            # 빠른 움직임은 앞뒤 샘플도 크게 바뀌고 색 분포는 비슷하다. 둘 중 하나는 달라야 경계다
            side = max(gd[i - 1], gd[i + 1] if i + 1 < n else 0.0)
            if hd[i] >= CUT_HIST or g >= CUT_ISOLATION * side:
                cuts.append((t, float(g)))
                continue
        # 밝기는 그대로인데 색만 한 번에 바뀐 경계 (회색 → 같은 밝기의 빨강 등). 밝기 차이로는 못 잡는다.
        # 알록달록한 빠른 움직임은 앞뒤 샘플의 색 분포도 크게 바뀌니 혼자 튈 때만 경계로 본다
        h_side = max(hd[i - 1], hd[i + 1] if i + 1 < n else 0.0)
        if hd[i] >= CUT_HIST_ALONE and hd[i] >= CUT_ISOLATION * h_side:
            colour_only.append(i)
    cuts += _dissolves_as_one_cut(colour_only, track.times, gd)
    cuts.sort()

    eps = 1e-6
    scenes = [Scene(0.0, duration, 1.0)]
    for t, g in cuts:
        if t - scenes[-1].start < MIN_SCENE_SEC - eps:
            if len(scenes) == 1:
                continue  # 첫 장면은 앞 장면이 없으니 이 경계를 버린다
            scenes.pop()  # 짧은 장면을 앞 장면에 합친다
        scenes[-1].end = t
        scenes.append(Scene(t, duration, g))
    # 끝이 너무 짧게 남으면 앞 장면에 합친다
    if len(scenes) > 1 and scenes[-1].end - scenes[-1].start < MIN_SCENE_SEC - eps:
        scenes.pop()
        scenes[-1].end = duration
    return scenes


def detect_events(track: MotionTrack) -> list[float]:
    n = len(track.times)
    if n == 0:
        return []
    step = sample_step(track)
    moving = track.local_diff >= EVENT_QUIET
    # 각 샘플이 속한 "움직임 중" 구간의 길이
    run_len = np.zeros(n)
    i = 0
    while i < n:
        if not moving[i]:
            i += 1
            continue
        j = i
        while j < n and moving[j]:
            j += 1
        run_len[i:j] = (j - i) * step
        i = j

    events: list[float] = []
    for i in range(n):
        if (track.local_diff[i] >= EVENT_LOCAL and track.global_diff[i] < CUT_GLOBAL
                and run_len[i] < EVENT_MAX_RUN_SEC):
            t = float(track.times[i])
            if events and t - events[-1] <= EVENT_MERGE_SEC:
                continue
            events.append(t)
    return events


def detect_small_changes(track: MotionTrack) -> list[float]:
    """가만히 있는 화면에서 작은 곳(자막, 숫자)만 바뀐 샘플 시각."""
    n = len(track.times)
    moving = track.local_diff >= EVENT_QUIET
    found: list[float] = []
    for i in range(n):
        if ((track.fine_diff[i] < SMALL_FINE and track.text_diff[i] < SMALL_TEXT)
                or track.local_diff[i] >= EVENT_LOCAL or track.global_diff[i] >= CUT_GLOBAL):
            continue
        if (i > 0 and moving[i - 1]) or (i + 1 < n and moving[i + 1]):
            continue  # 움직이는 중에 생긴 차이는 작은 변화가 아니다
        t = float(track.times[i])
        if found and t - found[-1] <= EVENT_MERGE_SEC:
            continue
        found.append(t)
    return found


def small_change_shot(track: MotionTrack, t: float) -> float:
    """작은 변화 t의 사진 시각. 바뀐 칸에 글자·무늬가 더 많은 쪽을 찍는다 (자막이 사라진 변화면 앞 샘플)."""
    i = int(np.searchsorted(track.times, t))
    if i <= 0 or i >= len(track.times):
        return t
    before, after = track.thumbs[i - 1].astype(np.float32), track.thumbs[i].astype(np.float32)
    diff = _fine_cells(np.abs(after - before)).mean(axis=(2, 3))
    changed = diff >= 0.5 * diff.max()
    content_before = _fine_cells(before).std(axis=(2, 3))[changed].mean()
    content_after = _fine_cells(after).std(axis=(2, 3))[changed].mean()
    return float(track.times[i - 1] if content_before > content_after else track.times[i])


def detect_flickers(track: MotionTrack) -> list[float]:
    """샘플 사이에 나타났다가 다음 샘플 전에 사라진 변화의 프레임 시각.
    EVENT_MERGE_SEC 안에 이어진 것은 하나로 묶고 가장 센 것만 남긴다."""
    if track.keyframes_only:
        return []
    found: list[tuple[float, float]] = []  # (시각, 세기)
    last = -math.inf
    for i in range(len(track.times)):
        peak = float(track.between_peak[i])
        if peak < SMALL_FINE or track.fine_diff[i] >= FLICKER_KEEP * peak:
            continue
        t = float(track.between_time[i])
        if t - last <= EVENT_MERGE_SEC:
            if peak > found[-1][1]:
                found[-1] = (t, peak)
        else:
            found.append((t, peak))
        last = t
    return [t for t, _ in found]


def gap_hints(track: MotionTrack) -> list[float]:
    """압축 정보만 튄 곳. 프레임을 다 보지 않는 키프레임 모드에서만 쓴다."""
    if not track.keyframes_only:
        return []
    pb = track.packet_bins
    n = len(pb)
    if n == 0:
        return []
    median = float(np.median(pb))
    hints: list[float] = []
    for i in range(n):
        size = pb[i]
        if size <= 0 or size < median * HINT_FACTOR_MEDIAN:
            continue
        around = np.concatenate([pb[max(i - 2, 0):i], pb[i + 1:i + 3]])
        if len(around) and size < around.mean() * HINT_FACTOR_NEIGHBOR:
            continue
        t = i * BIN_SEC + 0.125
        near = np.abs(track.times - t) <= BIN_SEC
        if np.any(track.local_diff[near] >= HINT_LOCAL):
            continue
        if hints and t - hints[-1] <= HINT_MERGE_SEC:
            continue
        hints.append(t)
    return hints
