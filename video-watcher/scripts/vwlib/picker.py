"""사진 예산 안에서 어느 순간을 볼지 고른다."""
from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field

import numpy as np

from .motion import EVENT_LOCAL, SMALL_FINE, MotionTrack, Scene, cell_diffs, sample_step

BURST_MIN_LOCAL = 0.02
BURST_MEDIAN_FACTOR = 3
BURST_MIN_SEC = 0.3
BURST_MERGE_SEC = 0.2
BURST_MAX_SEC = 3.0
BURST_FRAMES = 9
SCENE_OFFSET = 0.3
LONG_SCENE_SEC = 10.0
DUP_DIFF = 0.02
FILL_REASONS = ("small", "long")  # 꼭 볼 것을 남긴 뒤 남는 자리를 시간상 고르게 채운다
SHEET_COVER = 0.8  # 장면의 이만큼이 모음판 구간 안이면 모음판이 그 장면의 사진이다


@dataclass
class Pick:
    time: float
    scene_index: int
    reason: str  # "scene" | "event" | "flicker" | "small" | "long"
    change_time: float | None = None  # "small": 이 사진이 보여 주는 변화의 시각 (앞 샘플을 찍으면 time과 다르다)
    small_seen: list[float] = field(default_factory=list)  # 따로 사진이 없는데 이 사진에 보이는 작은 변화 시각


@dataclass
class Burst:
    start: float
    end: float
    times: list[float]


@dataclass
class Selection:
    picks: list[Pick]
    bursts: list[Burst]
    unpictured_scenes: list[int]
    unpictured_small: list[float] = field(default_factory=list)
    unpictured_flickers: list[float] = field(default_factory=list)
    covered_scenes: list[int] = field(default_factory=list)  # 모음판이 사진 몫을 하는 장면


def image_budget(duration: float) -> int:
    return max(12, min(30, round(8 + duration / 10)))


def _find_bursts(track: MotionTrack, limit: int, duration: float) -> list[Burst]:
    n = len(track.times)
    if n == 0 or limit <= 0:
        return []
    step = sample_step(track)
    loc = track.local_diff
    thr = max(BURST_MIN_LOCAL, BURST_MEDIAN_FACTOR * float(np.median(loc)))
    hot = loc >= thr

    runs: list[list[int]] = []  # [첫 샘플, 마지막 샘플]
    i = 0
    while i < n:
        if not hot[i]:
            i += 1
            continue
        j = i
        while j + 1 < n and hot[j + 1]:
            j += 1
        if (j - i + 1) * step >= BURST_MIN_SEC - 1e-6:
            runs.append([i, j])
        i = j + 1

    merged: list[list[int]] = []
    for r in runs:
        if merged and track.times[r[0]] - track.times[merged[-1][1]] <= BURST_MERGE_SEC + 1e-6:
            merged[-1][1] = r[1]
        else:
            merged.append(r)

    spans: list[tuple[float, float, float]] = []  # (시작, 끝, 격렬함)
    for a, b in merged:
        # 샘플 하나는 앞뒤 반 샘플씩을 대표한다. 거친 트랙에서도 길이가 0이 되지 않게 한다
        start = max(float(track.times[a]) - step / 2, 0.0)
        end = min(float(track.times[b]) + step / 2, max(duration, float(track.times[b])))
        if end <= start:
            end = start + step / 2
        score = float(loc[a:b + 1].mean())
        # 긴 움직임 구간도 영상에서 차지하는 몫만큼만 모음판을 쓴다 (9장은 구간 전체에 고르게)
        share = max(1, round(limit * (end - start) / max(duration, end - start)))
        pieces = min(max(1, math.ceil((end - start) / BURST_MAX_SEC - 1e-9)), share)
        width = (end - start) / pieces
        for k in range(pieces):
            spans.append((start + k * width, start + (k + 1) * width, score))

    if len(spans) > limit:
        spans = sorted(spans, key=lambda s: -s[2])[:limit]
        spans.sort()
    return [Burst(s, e, [float(t) for t in np.linspace(s, e, BURST_FRAMES)]) for s, e, _ in spans]


def _scene_of(scenes: list[Scene], t: float) -> int:
    idx = 0
    for k, sc in enumerate(scenes):
        if sc.start <= t + 1e-9:
            idx = k
    return idx


def _spread(fixed: list[float], pool: list[Pick], room: int) -> list[Pick]:
    """이미 남긴 사진에서 시간상 가장 먼 후보부터 room개 고른다. 거리가 같으면 작은 변화, 그다음 이른 시각."""
    pool = list(pool)
    dist = [min((abs(p.time - t) for t in fixed), default=math.inf) for p in pool]
    chosen: list[Pick] = []
    while pool and len(chosen) < room:
        k = min(range(len(pool)), key=lambda j: (-dist[j], pool[j].reason != "small", pool[j].time))
        best = pool.pop(k)
        dist.pop(k)
        chosen.append(best)
        dist = [min(d, abs(p.time - best.time)) for d, p in zip(dist, pool)]
    return chosen


def _same_picture(a: np.ndarray, b: np.ndarray, fine: bool) -> bool:
    """R8: 4×4 칸 평균 차이. R12: 작은 변화(자막 등)는 4×4 칸에 묻히므로 16×9 칸으로 본다."""
    _, loc, fin = cell_diffs(np.stack([a, b]))
    return float((fin if fine else loc)[1]) < DUP_DIFF


def _sheet_share(sc: Scene, bursts: list[Burst]) -> float:
    length = sc.end - sc.start
    if length <= 0:
        return 0.0
    return sum(max(0.0, min(sc.end, b.end) - max(sc.start, b.start)) for b in bursts) / length


def pick_frames(track: MotionTrack, scenes: list[Scene], events: list[float],
                duration: float, budget: int, small: Sequence[float] = (),
                flickers: Sequence[float] = (), small_shots: Sequence[float] | None = None) -> Selection:
    """small_shots: 작은 변화마다 찍을 시각 (small과 같은 순서). 없으면 변화 시각 그대로."""
    limit = budget // 3
    bursts = _find_bursts(track, limit, duration)
    covered = [k for k, sc in enumerate(scenes) if _sheet_share(sc, bursts) >= SHEET_COVER - 1e-9]

    def nearest(t: float) -> int:
        return int(np.argmin(np.abs(track.times - t)))

    def strength(p: Pick) -> float:  # 이벤트와 잠깐 나타남을 각자 기준값에 대한 배수로 비교한다
        if not len(track.times):
            return 0.0
        if p.reason == "event":
            return float(track.local_diff[nearest(p.time)]) / EVENT_LOCAL
        i = min(int(np.searchsorted(track.times, p.time)), len(track.times) - 1)
        return float(track.between_peak[i]) / SMALL_FINE  # 잠깐 나타난 프레임이 들어 있는 샘플 사이 구간

    def rank(p: Pick) -> tuple:
        if p.reason == "scene" and p.scene_index == 0:
            return (0, 0.0)
        if p.reason in ("event", "flicker"):
            return (1, -strength(p))
        sc = scenes[p.scene_index]
        return (2, -sc.cut_strength * math.log(1 + sc.end - sc.start))

    def scene_pick(k: int) -> Pick:
        sc = scenes[k]
        return Pick(sc.start + min(SCENE_OFFSET, (sc.end - sc.start) / 2), k, "scene")

    cands: list[Pick] = []
    for k, sc in enumerate(scenes):
        if k not in covered:
            cands.append(scene_pick(k))
        t = sc.start + LONG_SCENE_SEC
        while sc.end - sc.start > LONG_SCENE_SEC and t < sc.end - 1e-9:
            cands.append(Pick(t, k, "long"))
            t += LONG_SCENE_SEC
    cands += [Pick(t, _scene_of(scenes, t), "event") for t in events]
    flicks = [Pick(t, _scene_of(scenes, t), "flicker") for t in flickers]
    cands += sorted(flicks, key=lambda p: (-strength(p), p.time))[:limit]  # 꼭 볼 몫은 센 것부터 budget//3개
    shots = small if small_shots is None else small_shots
    cands += [Pick(s, _scene_of(scenes, s), "small", change_time=t) for t, s in zip(small, shots)]
    cands.sort(key=lambda p: p.time)

    kept: list[Pick] = []
    last_thumb, last_at = None, -1  # 썸네일로 비교한 마지막 사진과 kept 안의 자리
    for p in cands:
        if p.reason == "flicker":
            kept.append(p)  # 샘플 사이 프레임이라 샘플 썸네일끼리 비교하는 중복 제거는 뜻이 없다
            continue
        if len(track.times):
            thumb = track.thumbs[nearest(p.time)]
            # 구석의 작은 변화도 놓치지 않게 motion의 칸별 차이(local_diff)와 같은 기준을 쓴다
            if last_thumb is not None and _same_picture(last_thumb, thumb, p.reason == "small"):
                if p.reason == "scene" and kept[last_at].reason in FILL_REASONS:
                    old = kept[last_at]  # 같은 그림이면 꼭 남길 장면 사진으로 바꾸고, 작은 변화는 그 사진이 보여 준다
                    p.small_seen += [old.change_time] if old.reason == "small" else []
                    kept[last_at], last_thumb = p, thumb
                continue
            last_thumb, last_at = thumb, len(kept)
        kept.append(p)

    room = max(budget - len(bursts), 1)
    if len(kept) > room:
        must = sorted((p for p in kept if p.reason not in FILL_REASONS), key=rank)[:room]
        fill = _spread([p.time for p in must], [p for p in kept if p.reason in FILL_REASONS], room - len(must))
        kept = must + fill
    # 모음판이 맡은 장면의 따로 사진은 자리가 남을 때만 넣는다
    extra = sorted((scene_pick(k) for k in covered), key=rank)[:max(room - len(kept), 0)]
    kept = sorted(kept + extra, key=lambda p: p.time)

    shown = {p.scene_index for p in kept} | set(covered)
    unpictured = [k for k in range(len(scenes)) if k not in shown]
    small_done = {p.change_time for p in kept if p.reason == "small"} | {t for p in kept for t in p.small_seen}
    if len(track.times) > 1:  # 사진이 없는 작은 변화도 한 샘플 안의 남은 사진이 같은 그림(16×9 칸)이면 그 사진에 보인다
        step = sample_step(track)
        singles = [p for p in kept if p.reason != "flicker"]
        for t, s in zip(small, shots):
            if t in small_done:
                continue
            near = [p for p in singles if abs(p.time - s) <= step + 1e-6
                    and _same_picture(track.thumbs[nearest(p.time)], track.thumbs[nearest(s)], True)]
            if near:
                min(near, key=lambda p: abs(p.time - s)).small_seen.append(t)
                small_done.add(t)
    flick_done = {p.time for p in kept if p.reason == "flicker"}
    return Selection(kept, bursts, unpictured, [t for t in small if t not in small_done],
                     [t for t in flickers if t not in flick_done], covered)
