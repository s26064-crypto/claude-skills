import numpy as np

from vwlib.motion import (MotionTrack, Scene, analysis_plan, cell_diffs, detect_events, detect_flickers,
                          detect_scenes, detect_small_changes, measure_motion, small_change_shot)
from vwlib.picker import DUP_DIFF, image_budget, pick_frames
from vwlib.probe import DecodeStats, probe
from vwlib.render import fit, fmt_time, grab_frames, make_sheet, stamp


def test_budget():
    assert (image_budget(10), image_budget(120), image_budget(600)) == (12, 20, 30)


def test_fmt_time():
    assert fmt_time(83.4) == "1:23.4" and fmt_time(3605) == "1:00:05.0" and fmt_time(12.346, 2) == "0:12.35"


def _select(tmp_path, synth, budget=None, **kw):
    info = probe(synth(tmp_path / "v.mp4", **kw))
    tr = measure_motion(info, analysis_plan(info.duration, info.fps))
    sc = detect_scenes(tr, info.duration)
    return info, pick_frames(tr, sc, detect_events(tr), info.duration, budget or image_budget(info.duration))


def test_static_video_few_picks(tmp_path, synth):
    _, sel = _select(tmp_path, synth, duration=10)
    assert len(sel.picks) <= 2 and sel.bursts == []


def test_flash_is_picked_and_visible(tmp_path, synth):
    info, sel = _select(tmp_path, synth, duration=6, flashes=[(3.0, 3.3, "BANANA")])
    t = next(p.time for p in sel.picks if 3.0 <= p.time <= 3.3)
    (_, img), = grab_frames(info, [t])
    g = np.asarray(img.convert("L"), dtype=float)
    assert g[120:240, 160:480].mean() > g[:40, :40].mean() + 25


def test_motion_burst(tmp_path, synth):
    _, sel = _select(tmp_path, synth, duration=4, box=(1.0, 2.0))
    b = next(b for b in sel.bursts if b.start < 2.0 and b.end > 1.0)
    assert len(b.times) == 9 and b.times == sorted(b.times)


def test_budget_respected(tmp_path, synth):
    cols = [(i * 0.5, (220, 220, 220) if i % 2 else (20, 20, 20)) for i in range(40)]
    _, sel = _select(tmp_path, synth, budget=12, duration=20, scenes=cols)
    assert len(sel.picks) + len(sel.bursts) <= 12 and sel.unpictured_scenes


def test_short_video_has_a_pick(tmp_path, synth):
    assert len(_select(tmp_path, synth, duration=0.5)[1].picks) >= 1


def test_grab_frames_times(tmp_path, synth):
    info = probe(synth(tmp_path / "v.mp4", duration=3))
    got = grab_frames(info, [0.5, 1.0, 2.5])
    assert [round(t, 1) for t, _ in got] == [0.5, 1.0, 2.5]


def test_vertical_fit_and_sheet(tmp_path, synth):
    info = probe(synth(tmp_path / "v.mp4", duration=1, size=(720, 1280)))
    frames = grab_frames(info, [i / 10 for i in range(9)])
    assert fit(frames[0][1], 768).size == (432, 768)
    assert make_sheet(frames).size == (3 * 180, 3 * 320)


def test_stamp_only_top_left(tmp_path, synth):
    info = probe(synth(tmp_path / "v.mp4", duration=1))
    (_, img), = grab_frames(info, [0.5])
    a, b = np.asarray(img), np.asarray(stamp(img.copy(), 12.34))
    assert (a[:30, :120] != b[:30, :120]).any() and (a[200:, 300:] == b[200:, 300:]).all()


# --- grab_frames: 띄엄띄엄 요청(seek 경로), 빈 요청, 끝을 넘은 요청 ---

def test_grab_frames_sparse_seek(tmp_path, synth):
    info = probe(synth(tmp_path / "v.mp4", duration=10))
    want = [0.5, 5.0, 9.0]
    got = grab_frames(info, want)
    assert len(got) == 3
    assert all(abs(t - w) <= 1 / 30 + 1e-6 for (t, _), w in zip(got, want))


def test_grab_frames_sparse_seek_with_start_offset(tmp_path, synth):
    info = probe(synth(tmp_path / "v.mp4", duration=10, start_offset=1.5))
    want = [0.5, 5.0, 9.0]
    got = grab_frames(info, want)
    assert len(got) == 3
    assert all(abs(t - w) <= 1 / 30 + 1e-6 for (t, _), w in zip(got, want))


def test_grab_frames_empty(tmp_path, synth):
    info = probe(synth(tmp_path / "v.mp4", duration=1))
    assert grab_frames(info, []) == []


def test_grab_frames_past_end_returns_final_frame(tmp_path, synth):
    info = probe(synth(tmp_path / "v.mp4", duration=3))
    for want in ([1.0, 99.0], [1.0, 1.5, 99.0]):  # 띄엄띄엄 / 촘촘
        got = grab_frames(info, want)
        assert len(got) == len(want)
        t_prev, t_last = got[-2][0], got[-1][0]
        assert t_last > t_prev  # 직전 요청의 프레임이 아니라 영상의 마지막 프레임이다
        assert abs(t_last - (info.duration - 1 / info.fps)) <= 1.5 / info.fps


def test_dense_grab_near_end_seeks_instead_of_decoding_from_start(tmp_path, synth):
    info = probe(synth(tmp_path / "v.mp4", duration=60, fps=10, size=(160, 90), audio=False))
    stats = DecodeStats()
    got = grab_frames(info, [57.0, 57.1, 57.2], stats=stats)  # zoom처럼 촘촘한 요청
    assert [round(t, 1) for t, _ in got] == [57.0, 57.1, 57.2]
    assert stats.frames < 570 // 3  # 57초는 570번째 프레임이다. 그 앞 키프레임부터만 푼다


def test_grab_reseeks_only_for_far_targets(tmp_path, synth):
    info = probe(synth(tmp_path / "v.mp4", duration=60, fps=10, size=(160, 90), audio=False))
    stats = DecodeStats()
    want = [1.0, 1.5, 2.0, 55.0, 55.5]
    got = grab_frames(info, want, stats=stats)
    assert [round(t, 1) for t, _ in got] == want
    assert stats.frames < 300  # 2초 → 55초 사이는 디코딩하지 않고 건너뛴다


# --- 손으로 만든 MotionTrack: 영상 없이 고르기 규칙을 확인한다 ---

def _track(n, step, local=None, seed=0):
    times = np.arange(n) * step
    loc = np.zeros(n)
    for i, v in (local or {}).items():
        loc[i] = v
    thumbs = np.random.default_rng(seed).integers(0, 256, (n, 36, 64)).astype(np.uint8)
    return MotionTrack(times, np.zeros(n), loc, thumbs, np.zeros(1))


def _flat_track(n, step, hot_runs):
    """hot_runs: [(첫 칸, 마지막 칸, 세기)]. 사진 중복 제거에 걸리지 않도록 칸마다 다른 잡음 썸네일."""
    return _track(n, step, {i: v for a, b, v in hot_runs for i in range(a, b + 1)})


ONE_SCENE = [Scene(0.0, 10.0, 1.0)]


def test_tiny_budget_keeps_scene0_then_events_by_strength():
    tr = _track(120, 0.1, {10: 0.5, 50: 0.3, 90: 0.1})
    scenes = [Scene(i * 2.4, (i + 1) * 2.4, 1.0) for i in range(5)]
    sel = pick_frames(tr, scenes, [1.0, 5.0, 9.0], 12.0, 3)
    assert [(p.reason, round(p.time, 1)) for p in sel.picks] == [("scene", 0.3), ("event", 1.0), ("event", 5.0)]
    assert sel.unpictured_scenes == [1, 3, 4]


def test_budget_drops_long_before_scenes_and_ranks_scenes_by_strength():
    tr = _track(60, 0.5)
    scenes = [Scene(0.0, 25.0, 1.0), Scene(25.0, 27.0, 0.9), Scene(27.0, 30.0, 0.3)]
    sel = pick_frames(tr, scenes, [], 30.0, 12)
    assert sorted(p.reason for p in sel.picks) == ["long", "long", "scene", "scene", "scene"]
    sel = pick_frames(tr, scenes, [], 30.0, 3)
    assert [p.reason for p in sel.picks] == ["scene", "scene", "scene"] and sel.unpictured_scenes == []
    sel = pick_frames(tr, scenes, [], 30.0, 2)
    assert [(p.reason, p.scene_index) for p in sel.picks] == [("scene", 0), ("scene", 1)]
    assert sel.unpictured_scenes == [2]


def test_burst_nine_even_times_inside_span():
    sel = pick_frames(_flat_track(100, 0.1, [(10, 30, 0.2)]), ONE_SCENE, [], 10.0, 12)
    (b,) = sel.bursts
    assert b.times[0] == b.start and abs(b.times[-1] - b.end) < 1e-9
    steps = np.diff(b.times)
    assert len(b.times) == 9 and np.allclose(steps, steps[0]) and steps[0] > 0


def test_burst_longer_than_3s_is_split():
    sel = pick_frames(_flat_track(100, 0.1, [(10, 50, 0.2)]), ONE_SCENE, [], 10.0, 12)
    assert len(sel.bursts) == 2
    assert all(b.end - b.start <= 3.0 + 1e-9 for b in sel.bursts)
    assert abs(sel.bursts[0].end - sel.bursts[1].start) < 1e-9


def test_burst_gap_merge_at_0_2s_but_not_0_3s():
    merged = pick_frames(_flat_track(100, 0.1, [(10, 14, 0.2), (16, 20, 0.2)]), ONE_SCENE, [], 10.0, 12)
    apart = pick_frames(_flat_track(100, 0.1, [(10, 14, 0.2), (17, 21, 0.2)]), ONE_SCENE, [], 10.0, 12)
    assert len(merged.bursts) == 1 and len(apart.bursts) == 2


def test_burst_count_capped_at_budget_div_3_keeping_strongest():
    runs = [(5, 9, 0.1), (30, 34, 0.3), (60, 64, 0.2)]
    sel = pick_frames(_flat_track(100, 0.1, runs), ONE_SCENE, [], 10.0, 6)
    assert len(sel.bursts) == 2
    assert [round(b.start) for b in sel.bursts] == [3, 6]  # 센 두 구간(0.3, 0.2)만, 시간순
    assert len(sel.picks) + len(sel.bursts) <= 6


def test_burst_on_coarse_track_has_length():
    # 샘플 간격이 0.3초 이상이면 뜨거운 샘플 하나만으로 구간이 되는데, 길이가 0이 되면 안 된다
    for hot in (5, 19):  # 가운데, 맨 끝(영상 길이로 잘림)
        sel = pick_frames(_flat_track(20, 0.5, [(hot, hot, 0.3)]), [Scene(0.0, 10.0, 1.0)], [], 10.0, 12)
        (b,) = sel.bursts
        assert 0.0 <= b.start < b.end <= 10.0
        assert len(set(b.times)) == 9 and b.times == sorted(b.times)


def test_fill_spreads_small_and_long_picks():
    tr = _track(1000, 0.1)  # 100초 한 장면. 칸마다 다른 썸네일이라 중복 제거에 안 걸린다
    small = [5.0 + 10 * k for k in range(10)]  # 5, 15, …, 95초
    sel = pick_frames(tr, [Scene(0.0, 100.0, 1.0)], [], 100.0, 3, small=small)
    times = [p.time for p in sel.picks]
    assert sel.picks[0].reason == "scene" and len(times) == 3
    assert 35 <= times[1] <= 65 and times[2] >= 85  # 처음 · 가운데 · 끝 쪽
    assert sorted(sel.unpictured_small + [p.time for p in sel.picks if p.reason == "small"]) == small


def test_fill_tie_prefers_small_then_earlier():
    tr = _track(300, 0.1)
    # 장면 0.3초와 이벤트 4초·28초가 먼저 남는다. 남은 한 자리는 거리가 8초로 같은
    # 12초(작은 변화)와 20초(긴 장면)가 다투는데, 작은 변화가 이긴다
    sel = pick_frames(tr, [Scene(0.0, 30.0, 1.0)], [4.0, 28.0], 30.0, 4, small=[12.0])
    assert [(p.reason, p.time) for p in sel.picks][1:] == [("event", 4.0), ("small", 12.0), ("event", 28.0)]


def test_small_change_is_picked(tmp_path, synth):
    captions = [(0, 3, "GOOD MORNING EVERYONE\nAND WELCOME"), (3, 6, "TODAY WE TALK\nABOUT HISTORY")]
    info = probe(synth(tmp_path / "v.mp4", duration=6, audio=False, captions=captions))
    tr = measure_motion(info, analysis_plan(info.duration, info.fps))
    small = detect_small_changes(tr)
    sel = pick_frames(tr, detect_scenes(tr, 6.0), detect_events(tr), 6.0, 12, small=small)
    assert small and [p.time for p in sel.picks if p.reason == "small"] == small
    assert sel.unpictured_small == []


def test_flicker_is_picked_and_visible(tmp_path, synth):
    info = probe(synth(tmp_path / "v.mp4", duration=6, audio=False, flashes=[(121 / 30, 122 / 30, "BANANA")]))
    tr = measure_motion(info, analysis_plan(info.duration, info.fps))
    flickers = detect_flickers(tr)
    # 샘플 썸네일로는 앞 사진과 똑같아 보이지만 중복 제거에 걸리면 안 된다
    sel = pick_frames(tr, detect_scenes(tr, 6.0), detect_events(tr), 6.0, 12, flickers=flickers)
    t = next(p.time for p in sel.picks if p.reason == "flicker")
    assert sel.unpictured_flickers == []
    (_, img), = grab_frames(info, [t])
    g = np.asarray(img.convert("L"), dtype=float)
    assert g[120:240, 160:480].mean() > g[:40, :40].mean() + 25


def test_long_burst_gets_its_share_of_sheets():
    tr = _flat_track(1000, 0.1, [(0, 135, 0.2)])  # 100초 중 처음 13.5초가 계속 움직인다
    scenes = [Scene(0.0, 2.7, 1.0), Scene(2.7, 5.8, 1.0), Scene(5.8, 8.8, 1.0), Scene(8.8, 13.5, 1.0),
              Scene(13.5, 100.0, 1.0)]
    small = [14.0 + k for k in range(30)]
    sel = pick_frames(tr, scenes, [], 100.0, 21, small=small)
    (b,) = sel.bursts  # 길이로는 5조각이지만 영상의 13.5%라 7 × 0.135 → 1장
    assert b.start <= 0.1 and b.end >= 13.4 and b.times[0] == b.start and b.times[-1] == b.end
    assert sel.covered_scenes == [0, 1, 2, 3] and sel.unpictured_scenes == []
    assert len(sel.picks) == 20 and all(p.time >= 13.5 for p in sel.picks)  # 남는 자리가 없어 따로 사진 없음
    roomy = pick_frames(tr, scenes, [], 100.0, 21)  # 자리가 남으면 모음판 장면도 따로 한 장씩
    assert [p.scene_index for p in roomy.picks if p.reason == "scene"] == [0, 1, 2, 3, 4]


def test_scene_pick_replaces_duplicate_fill_pick():
    tr = _track(300, 0.1)
    tr.thumbs[203] = tr.thumbs[202]  # 20.2초의 작은 변화와 20.3초의 장면 사진이 같은 그림
    scenes = [Scene(0.0, 20.0, 1.0), Scene(20.0, 30.0, 1.0)]
    sel = pick_frames(tr, scenes, [], 30.0, 12, small=[20.2])
    scene = next(p for p in sel.picks if p.reason == "scene" and round(p.time, 1) == 20.3)
    assert scene.small_seen == [20.2] and sel.unpictured_small == []  # 작은 변화는 바꾼 장면 사진에 보인다


def test_small_change_shown_by_nearby_photo():
    tr = _track(100, 0.1)
    tr.thumbs[51] = tr.thumbs[50]  # 5.1초 작은 변화는 한 샘플 앞 5.0초 이벤트 사진과 같은 그림
    sel = pick_frames(tr, ONE_SCENE, [5.0], 10.0, 12, small=[5.1])
    event = next(p for p in sel.picks if p.reason == "event")
    assert event.small_seen == [5.1] and sel.unpictured_small == []
    # 한 샘플 안이라도 그림이 다르면 그 사진이 보여 준다고 하지 않는다 (자리가 없어 작은 변화 사진은 빠진다)
    other = pick_frames(_track(100, 0.1), ONE_SCENE, [5.0], 10.0, 2, small=[5.1])
    assert [p.reason for p in other.picks] == ["scene", "event"]
    assert all(p.small_seen == [] for p in other.picks) and other.unpictured_small == [5.1]


def test_flicker_cap_keeps_scene_picks():
    tr = _track(300, 0.1)
    flickers = [1.05 + 2.9 * k for k in range(10)]
    for k, t in enumerate(flickers):
        tr.between_peak[int(np.searchsorted(tr.times, t))] = 0.3 + 0.01 * k  # 뒤로 갈수록 세다
    scenes = [Scene(i * 7.5, (i + 1) * 7.5, 1.0) for i in range(4)]
    sel = pick_frames(tr, scenes, [], 30.0, 12, flickers=flickers)
    assert [p.time for p in sel.picks if p.reason == "flicker"] == flickers[-4:]  # 센 것부터 12 // 3개
    assert sel.unpictured_flickers == flickers[:6]
    assert [p.scene_index for p in sel.picks if p.reason == "scene"] == [0, 1, 2, 3]


SWAP_CAPTIONS = [(0, 3, "AAA AAA AAA\nAAA AAA"), (4, 6, "BBB BBB BBB\nBBB BBB")]  # 3~4초는 자막 없음


def test_small_change_photo_shows_the_caption_side(tmp_path, synth):
    info = probe(synth(tmp_path / "v.mp4", duration=6, audio=False, captions=SWAP_CAPTIONS))
    tr = measure_motion(info, analysis_plan(info.duration, info.fps))
    small = detect_small_changes(tr)
    assert small == [3.0, 4.0]
    shots = [small_change_shot(tr, t) for t in small]
    assert [round(t, 1) for t in shots] == [2.9, 4.0]  # 자막이 사라진 변화는 앞 샘플을 찍는다

    def band(img):  # 자막 자리
        return np.asarray(img.convert("L"), dtype=float)[285:345, 100:540]
    aaa, blank, bbb = (band(img) for _, img in grab_frames(info, [1.0, 3.5, 5.0]))
    for (_, img), want, other in zip(grab_frames(info, shots), (aaa, bbb), (bbb, aaa)):
        got = band(img)
        assert np.abs(got - blank).mean() > 5  # 바탕과 다르다: 글자가 보인다
        assert np.abs(got - want).mean() < np.abs(got - other).mean()


def test_caption_swap_survives_dedupe(tmp_path, synth):
    # R12: 같은 자리 같은 길이 자막(AAA→BBB)은 4×4 칸으로는 앞 사진과 같은 그림이라, 작은 변화는 16×9 칸으로 본다
    info = probe(synth(tmp_path / "v.mp4", duration=6, audio=False, captions=SWAP_CAPTIONS))
    tr = measure_motion(info, analysis_plan(info.duration, info.fps))
    small = detect_small_changes(tr)
    sel = pick_frames(tr, detect_scenes(tr, 6.0), detect_events(tr), 6.0, 12, small=small,
                      small_shots=[small_change_shot(tr, t) for t in small])
    kept = [p for p in sel.picks if p.reason == "small"]
    assert [round(p.change_time, 1) for p in kept] == [4.0]  # 3.0초(AAA가 사라짐)는 0.3초 장면 사진과 같은 그림
    aaa, bbb = (tr.thumbs[int(np.argmin(np.abs(tr.times - t)))] for t in (0.3, kept[0].time))
    _, loc, fine = cell_diffs(np.stack([aaa, bbb]))
    assert loc[1] < DUP_DIFF <= fine[1]  # 4×4 칸 기준(R8)이었다면 버려졌을 차이


def test_small_pick_is_taken_at_shot_time():
    tr = _track(100, 0.1)
    sel = pick_frames(tr, [Scene(0.0, 10.0, 1.0)], [], 10.0, 12, small=[5.0], small_shots=[4.9])
    assert [(p.time, p.change_time) for p in sel.picks if p.reason == "small"] == [(4.9, 5.0)]
    assert sel.unpictured_small == []  # 변화 시각으로 사진이 있는지 따진다


def test_small_corner_change_survives_dedupe():
    tr = _track(120, 0.1)
    tr.thumbs[:] = 0
    tr.thumbs[50, :9, :16] = 26  # 4x4 칸 하나만 약 10% 바뀜 (전체 평균으로는 0.6%)
    sel = pick_frames(tr, [Scene(0.0, 12.0, 1.0)], [2.0, 5.0], 12.0, 12)
    times = [round(p.time, 1) for p in sel.picks]
    assert 5.0 in times      # 구석의 작은 변화는 남는다
    assert 2.0 not in times  # 아무것도 안 바뀐 이벤트는 버려진다
