import numpy as np

from vwlib.motion import (CUT_GLOBAL, CUT_GLOBAL_KEY, CUT_HIST_ALONE, CUT_ISOLATION, EVENT_LOCAL, AnalysisPlan, MotionTrack,
                          analysis_plan, detect_events, detect_flickers, detect_scenes,
                          detect_small_changes, gap_hints, measure_motion)
from vwlib.probe import probe

# 두 줄짜리 작은 자막이 3.0초에 바뀐다 (실제 영상의 자막 크기와 비슷하다)
CAPTIONS = [(0, 3, "GOOD MORNING EVERYONE\nAND WELCOME"), (3, 6, "TODAY WE TALK\nABOUT HISTORY")]
FLASH_FRAME = 121  # 30fps에서 이 한 장만 번쩍인다. 10fps 샘플(4.0초, 4.1초) 사이다


def test_analysis_plan():
    assert analysis_plan(60, 30) == AnalysisPlan(10, False)
    assert analysis_plan(600, 30) == AnalysisPlan(4, False)
    assert analysis_plan(3600, 30).keyframes_only is True
    assert analysis_plan(60, 8).sample_fps == 8


def _cuts(tmp_path, synth, **kw):
    info = probe(synth(tmp_path / "v.mp4", **kw))
    return detect_scenes(measure_motion(info, analysis_plan(info.duration, info.fps)), info.duration)


def test_scene_cuts_found(tmp_path, synth):
    s = _cuts(tmp_path, synth, duration=6, scenes=[(0, (200, 0, 0)), (2, (0, 200, 0)), (4, (0, 0, 200))])
    assert [round(x.start) for x in s] == [0, 2, 4] and all(abs(x.start - round(x.start)) <= 0.1 for x in s)


def test_times_relative_to_start(tmp_path, synth):
    s = _cuts(tmp_path, synth, duration=6, start_offset=1.5,
              scenes=[(0, (200, 0, 0)), (2, (0, 200, 0)), (4, (0, 0, 200))])
    assert [round(x.start) for x in s] == [0, 2, 4]


def _track(tmp_path, synth, plan=None, **kw):
    info = probe(synth(tmp_path / "v.mp4", **kw))
    return measure_motion(info, plan or analysis_plan(info.duration, info.fps))


def test_flash_is_event_not_cut(tmp_path, synth):
    tr = _track(tmp_path, synth, duration=6, flashes=[(3.0, 3.3, "BANANA")])
    assert any(2.95 <= t <= 3.1 for t in detect_events(tr))
    assert len(detect_scenes(tr, 6.0)) == 1


def test_box_motion_not_cut_or_event(tmp_path, synth):
    tr = _track(tmp_path, synth, duration=4, box=(1.0, 2.0))
    assert len(detect_scenes(tr, 4.0)) == 1 and detect_events(tr) == []


def test_static_has_one_scene_no_hints(tmp_path, synth):
    tr = _track(tmp_path, synth, duration=10)
    assert len(detect_scenes(tr, 10.0)) == 1 and gap_hints(tr) == [] and detect_events(tr) == []


def test_short_video(tmp_path, synth):
    s = _cuts(tmp_path, synth, duration=0.5)
    assert len(s) == 1 and s[0].start == 0 and abs(s[0].end - 0.5) < 0.05


def test_packet_hint_between_samples(tmp_path, synth):
    # 압축 정보 단서는 키프레임만 보는 긴 영상에서만 쓴다.
    # 한 프레임짜리 번쩍임. 가는 "X" 한 글자는 압축 크기가 기준(중간값의 4배) 바로 밑이라 글꼴에 따라 흔들렸다.
    info = probe(synth(tmp_path / "v.mp4", duration=10, flashes=[(5.2, 5.24, "BANANA")]))
    track = measure_motion(info, AnalysisPlan(0, True))
    assert all(abs(t - 5.2) > 0.3 for t in track.times)  # 번쩍임은 어느 샘플에도 없다
    assert any(abs(t - 5.2) <= 0.3 for t in gap_hints(track))


def test_no_gap_hints_when_every_frame_is_decoded(tmp_path, synth):
    # 번쩍임 때문에 압축 정보가 크게 튀지만, 프레임을 다 디코딩하면 단서 대신 직접 잡는다
    info = probe(synth(tmp_path / "v.mp4", duration=10, audio=False, flashes=[(5.2, 5.24, "X")]))
    track = measure_motion(info, AnalysisPlan(2, False))
    assert gap_hints(track) == []
    assert any(abs(t - 5.2) <= 0.05 for t in detect_flickers(track))


def test_short_scene_merges_into_previous():
    times = np.arange(0, 4, 0.05)
    g = np.zeros(len(times))
    g[int(round(2.0 / 0.05))] = 0.5
    g[int(round(2.05 / 0.05))] = 0.5
    # 붙어 있는 두 경계는 서로 이웃이라 "혼자 튐"이 아니다. 색 분포가 바뀐 진짜 경계로 둔다
    tr = MotionTrack(times, g, g.copy(), np.zeros((len(times), 36, 64), np.uint8), np.zeros(16), [],
                     hist_diff=g.copy())
    s = detect_scenes(tr, 4.0)
    assert [(round(x.start, 2), round(x.end, 2)) for x in s] == [(0.0, 2.05), (2.05, 4.0)]


def test_cut_needs_colour_change_or_isolation():
    times = np.arange(41) * 0.1
    g = np.zeros(41)
    hist = np.zeros(41)
    g[10] = 0.2                  # 혼자 튐 → 경계
    g[20:23] = 0.2               # 이어지는 큰 변화(빠른 움직임) → 경계 아님
    g[30:32] = 0.2
    hist[31] = 0.5               # 둘 다 이웃이 크지만 3.1초는 색 분포가 바뀜 → 경계
    g[40] = 0.2                  # 마지막 샘플: 없는 이웃은 0으로 본다 → 경계
    tr = MotionTrack(times, g, g.copy(), np.zeros((41, 36, 64), np.uint8), np.zeros(1), hist_diff=hist)
    s = detect_scenes(tr, 4.5)
    assert [round(x.start, 1) for x in s] == [0.0, 1.0, 3.1, 4.0]


def test_flickers_merge_keep_strongest():
    times = np.arange(50) * 0.1
    peak, when = np.zeros(50), np.full(50, np.nan)
    for i, p in ((10, 0.1), (11, 0.3), (12, 0.2), (30, 0.1)):  # 0.95·1.05·1.15초는 0.2초 안에 이어진다
        peak[i], when[i] = p, times[i] - 0.05
    tr = MotionTrack(times, np.zeros(50), np.zeros(50), np.zeros((50, 36, 64), np.uint8), np.zeros(1),
                     between_peak=peak, between_time=when)
    assert [round(t, 2) for t in detect_flickers(tr)] == [1.05, 2.95]


def test_keyframes_only_samples_on_keyframes(tmp_path, synth):
    info = probe(synth(tmp_path / "v.mp4", duration=20))
    tr = measure_motion(info, AnalysisPlan(0, True))
    assert len(tr.times) >= 2 and len(tr.keyframe_times) == len(tr.times)
    assert all(min(abs(k - t) for k in tr.keyframe_times) < 0.05 for t in tr.times)
    assert tr.keyframes_only and detect_flickers(tr) == []


def test_periodic_keyframes_give_no_hints(tmp_path, synth):
    info = probe(synth(tmp_path / "v.mp4", duration=20))
    tr = measure_motion(info, AnalysisPlan(0, True))  # 단서를 쓰는 모드에서 확인한다
    assert len(tr.keyframe_times) >= 2
    assert gap_hints(tr) == []


def test_fast_pan_is_one_scene(tmp_path, synth):
    tr = _track(tmp_path, synth, duration=3, audio=False, pan=[(0, 3, (255, 255, 255))])
    assert (tr.global_diff >= CUT_GLOBAL).sum() >= 20  # 예전 규칙이면 샘플마다 장면 전환이었다
    assert len(detect_scenes(tr, 3.0)) == 1


def test_pan_colour_switch_is_one_cut(tmp_path, synth):
    tr = _track(tmp_path, synth, duration=4, audio=False, scenes=[(0, (0, 0, 0))],
                pan=[(0, 2, (255, 60, 60)), (2, 4, (80, 80, 255))])
    assert (tr.global_diff >= CUT_GLOBAL).sum() >= 20  # 줄무늬가 지나가는 내내 크게 바뀐다
    s = detect_scenes(tr, 4.0)
    assert len(s) == 2 and abs(s[1].start - 2.0) <= 0.15
    i = int(np.argmin(np.abs(tr.times - s[1].start)))
    # 앞뒤 샘플도 크게 바뀌는 중이라 "혼자 튐"으로는 못 잡는다 — 색 분포 규칙이 잡은 경계다
    assert tr.global_diff[i] < CUT_ISOLATION * max(tr.global_diff[i - 1], tr.global_diff[i + 1])


def test_caption_change_is_small_change(tmp_path, synth):
    tr = _track(tmp_path, synth, duration=6, audio=False, captions=CAPTIONS)
    small = detect_small_changes(tr)
    assert len(small) == 1 and abs(small[0] - 3.0) <= 0.15
    i = int(np.argmin(np.abs(tr.times - small[0])))
    assert tr.local_diff[i] < EVENT_LOCAL  # 예전 4×4 칸 기준으로는 못 잡는 크기다
    assert detect_events(tr) == [] and len(detect_scenes(tr, 6.0)) == 1


# 한 줄 자막이 비슷한 길이의 다른 자막으로 곧장 바뀐다. 64×36 썸네일에서는 두 글이 거의 같은 회색이 된다
ONE_LINE = [(1, 3, "The first caption here"), (3, 5, "Another line of words")]


def _near(found, want, tol=0.15):
    return len(found) == len(want) and all(abs(f - w) <= tol for f, w in zip(found, want))


def test_one_line_caption_swapping_to_another_is_small_change(tmp_path, synth):
    tr = _track(tmp_path, synth, duration=6, audio=False, captions=ONE_LINE)
    assert _near(detect_small_changes(tr), [1.0, 3.0, 5.0])


def test_thin_small_caption_appearing_is_small_change(tmp_path, synth):
    # 높이의 1/30쯤 되는 가는 자막 (실제 영상의 한글 자막처럼 64×36에서는 2px도 안 된다)
    tr = _track(tmp_path, synth, duration=6, audio=False, captions=[(1, 5, "Thin small words")], caption_px=12)
    assert _near(detect_small_changes(tr), [1.0, 5.0])


def test_talking_mouth_is_not_small_change(tmp_path, synth):
    # 가만한 화면에서 작은 곳이 쉬지 않고 바뀌면 자막이 아니라 움직임이다 (말하는 입, 깜빡이는 눈)
    tr = _track(tmp_path, synth, duration=6, audio=False, wiggle=[(0, 6)])
    assert detect_small_changes(tr) == []


def test_caption_swap_beside_a_talking_mouth_is_still_found(tmp_path, synth):
    tr = _track(tmp_path, synth, duration=6, audio=False, wiggle=[(0, 6)], captions=ONE_LINE)
    assert _near(detect_small_changes(tr), [1.0, 3.0, 5.0])


def test_one_frame_flash_between_samples_is_flicker(tmp_path, synth):
    tr = _track(tmp_path, synth, duration=6, audio=False,
                flashes=[(FLASH_FRAME / 30, (FLASH_FRAME + 1) / 30, "BANANA")])
    assert np.min(np.abs(tr.times - FLASH_FRAME / 30)) > 0.02  # 샘플은 그 프레임을 보지 않는다
    flickers = detect_flickers(tr)
    assert len(flickers) == 1 and abs(flickers[0] - FLASH_FRAME / 30) <= 1 / 30 + 1e-6
    assert detect_events(tr) == [] and detect_small_changes(tr) == []


def test_vfr_gap_keeps_sample_spacing(tmp_path, synth):
    info = probe(synth(tmp_path / "v.mp4", duration=10, audio=False, drop=[(2, 8)]))  # 2~8초에 프레임이 없다
    tr = measure_motion(info, analysis_plan(info.duration, info.fps))
    after = tr.times[tr.times >= 8.0]
    assert len(after) >= 15 and abs(after[0] - 8.0) < 0.05
    assert np.median(np.diff(after)) >= 0.09  # 빈 구간 뒤에도 초당 10장 간격 (모든 프레임을 샘플로 잡지 않는다)


# 밝기가 거의 같은 색끼리 바뀐다 (회색 → 빨강 → 초록, 밝기 약 60). 사람은 장면 전환으로 본다
EQUAL_BRIGHTNESS = [(0, (60, 60, 60)), (2, (130, 30, 40)), (4, (30, 80, 40))]


def test_equal_brightness_colour_cut_found(tmp_path, synth):
    tr = _track(tmp_path, synth, duration=6, audio=False, scenes=EQUAL_BRIGHTNESS)
    s = detect_scenes(tr, 6.0)
    assert [round(x.start) for x in s] == [0, 2, 4]
    for x in s[1:]:
        i = int(np.argmin(np.abs(tr.times - x.start)))
        assert tr.global_diff[i] < CUT_GLOBAL_KEY  # 밝기로는 못 잡는다 — 색 분포가 잡은 경계다


def test_colour_only_cut_needs_isolated_hist_jump():
    times = np.arange(41) * 0.1
    g = np.zeros(41)
    hist = np.zeros(41)
    hist[10] = 0.9               # 밝기는 그대로, 색만 한 번에 바뀜 → 경계
    hist[20:30] = 0.7            # 색이 샘플마다 크게 바뀌는 중(알록달록한 빠른 움직임) → 경계 아님
    hist[35] = CUT_HIST_ALONE - 0.05  # 색이 조금 바뀜 → 경계 아님
    tr = MotionTrack(times, g, g.copy(), np.zeros((41, 36, 64), np.uint8), np.zeros(1), hist_diff=hist)
    assert [round(x.start, 1) for x in detect_scenes(tr, 4.5)] == [0.0, 1.0]


RED, GREEN, BLACK = (200, 40, 40), (40, 160, 60), (0, 0, 0)


def test_dissolve_is_one_cut(tmp_path, synth):
    # 단색 화면이 서서히 바뀌면 색 분포가 칸을 넘을 때마다 띄엄띄엄 튄다. 사람은 전환 한 번으로 본다
    for start, end in [(2.5, 3.5), (2.0, 4.0)]:
        tr = _track(tmp_path, synth, duration=6, audio=False, scenes=[(0, RED), (3, GREEN)], dissolves=[(start, end)])
        s = detect_scenes(tr, 6.0)
        assert len(s) == 2 and start <= s[1].start <= end, (start, end, [x.start for x in s])


def test_fade_through_black_is_one_cut(tmp_path, synth):
    tr = _track(tmp_path, synth, duration=6, audio=False, scenes=[(0, RED), (3, BLACK), (3.5, GREEN)],
                dissolves=[(2.5, 3.0), (3.0, 3.5)])
    s = detect_scenes(tr, 6.0)
    assert len(s) == 2 and 2.5 <= s[1].start <= 3.5


def test_colour_cuts_with_still_frames_between_stay_apart():
    # 같은 밝기의 색 화면이 0.6초 만에 다시 바뀐다. 사이 화면이 멈춰 있으니 디졸브가 아니라 전환 두 번이다
    times = np.arange(41) * 0.1
    g = np.zeros(41)
    hist = np.zeros(41)
    hist[10] = hist[16] = 0.9
    tr = MotionTrack(times, g, g.copy(), np.zeros((41, 36, 64), np.uint8), np.zeros(1), hist_diff=hist)
    assert [round(x.start, 1) for x in detect_scenes(tr, 4.5)] == [0.0, 1.0, 1.6]


def test_camera_grain_is_not_change(tmp_path, synth):
    # 어두운 곳에서 찍은 영상처럼 프레임마다 잡음이 끓어도 멈춘 화면이다
    tr = _track(tmp_path, synth, duration=6, audio=False, noise=12)
    assert len(detect_scenes(tr, 6.0)) == 1
    assert detect_events(tr) == [] and detect_small_changes(tr) == [] and detect_flickers(tr) == []
