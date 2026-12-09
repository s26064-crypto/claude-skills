"""예상 시간이 이 PC에서 실제로 걸린 화면 훑기 시간을 배워 맞춰지는지 본다.
(conftest가 테스트마다 VW_SPEED_FILE을 빈 임시 파일 자리로 바꿔 둔다.)"""
from pathlib import Path

import pytest

from vwlib import eta
from vwlib.motion import analysis_plan
from vwlib.probe import VideoInfo

INFO = VideoInfo(Path("x.mp4"), 120.0, 30.0, 1280, 720, True, 0.0)
PLAN = analysis_plan(120.0, 30.0)


def test_first_run_on_this_pc_sets_the_speed():
    raw = eta.screen_seconds(INFO, PLAN)
    eta.record_screen(INFO, PLAN, raw * 0.5)  # 이 PC는 어림값의 절반이면 끝났다
    assert eta.screen_seconds(INFO, PLAN) == pytest.approx(raw * 0.5, rel=0.01)


def test_overview_estimate_uses_the_learned_speed():
    total, raw = eta.overview_seconds(INFO, PLAN, None), eta.screen_seconds(INFO, PLAN)
    eta.record_screen(INFO, PLAN, raw * 0.5)
    assert eta.overview_seconds(INFO, PLAN, None) == pytest.approx(total - raw * 0.5, rel=0.01)


def test_later_runs_move_the_speed_partway():
    raw = eta.screen_seconds(INFO, PLAN)
    eta.record_screen(INFO, PLAN, raw * 0.5)
    eta.record_screen(INFO, PLAN, raw * 0.3)  # 한 번 빨랐다고 바로 따라가지 않는다
    assert raw * 0.3 < eta.screen_seconds(INFO, PLAN) < raw * 0.5


def test_one_strange_run_cannot_make_the_estimate_absurd():
    raw = eta.screen_seconds(INFO, PLAN)
    eta.record_screen(INFO, PLAN, raw * 100)  # 다른 일로 PC가 멈췄던 실행
    assert eta.screen_seconds(INFO, PLAN) <= raw * 4


def test_short_videos_teach_nothing():
    raw = eta.screen_seconds(INFO, PLAN)
    short = VideoInfo(Path("s.mp4"), 3.0, 30.0, 640, 360, False, 0.0)
    eta.record_screen(short, analysis_plan(3.0, 30.0), 2.0)  # 여는 시간이 대부분인 실행
    assert eta.screen_seconds(INFO, PLAN) == pytest.approx(raw)


def test_speech_time_is_not_scaled_by_screen_speed():
    whisper = eta.overview_seconds(INFO, PLAN, "small") - eta.overview_seconds(INFO, PLAN, None)
    eta.record_screen(INFO, PLAN, eta.screen_seconds(INFO, PLAN) * 0.5)
    assert eta.overview_seconds(INFO, PLAN, "small") - eta.overview_seconds(INFO, PLAN, None) == pytest.approx(whisper)


def test_broken_speed_file_means_no_learning_yet(monkeypatch, tmp_path):
    raw = eta.screen_seconds(INFO, PLAN)
    bad = tmp_path / "broken.json"
    bad.write_text("{not json", encoding="utf-8")
    monkeypatch.setenv("VW_SPEED_FILE", str(bad))
    assert eta.screen_seconds(INFO, PLAN) == pytest.approx(raw)
    eta.record_screen(INFO, PLAN, raw * 0.5)  # 깨진 파일은 새 기록으로 바꿔 쓴다
    assert eta.screen_seconds(INFO, PLAN) == pytest.approx(raw * 0.5, rel=0.01)


def test_unwritable_speed_file_is_ignored(monkeypatch, tmp_path):
    raw = eta.screen_seconds(INFO, PLAN)
    monkeypatch.setenv("VW_SPEED_FILE", str(tmp_path))  # 파일 자리에 폴더가 있다
    eta.record_screen(INFO, PLAN, raw * 0.5)  # 오류 없이 넘어간다
    assert eta.screen_seconds(INFO, PLAN) == pytest.approx(raw)


def test_overview_records_its_screen_time(tmp_path, synth, monkeypatch):
    from vwlib.commands import run_overview
    seen = []
    monkeypatch.setattr(eta, "record_screen", lambda info, plan, actual: seen.append(actual))
    run_overview(synth(tmp_path / "v.mp4", duration=3, audio=False), speech="skip")
    assert len(seen) == 1 and 0 < seen[0] < 60


def test_sound_speed_is_learned_on_its_own():
    total, screen = eta.overview_seconds(INFO, PLAN, None), eta.screen_seconds(INFO, PLAN)
    raw = eta.sound_seconds(INFO)
    eta.record_sound(INFO, raw * 0.2)
    assert eta.sound_seconds(INFO) == pytest.approx(raw * 0.2, rel=0.01)
    assert eta.screen_seconds(INFO, PLAN) == pytest.approx(screen)
    assert eta.overview_seconds(INFO, PLAN, None) == pytest.approx(total - raw * 0.8, rel=0.01)


def test_learning_one_stage_keeps_the_other():
    screen, sound = eta.screen_seconds(INFO, PLAN), eta.sound_seconds(INFO)
    eta.record_screen(INFO, PLAN, screen * 0.5)
    eta.record_sound(INFO, sound * 0.5)
    assert eta.screen_seconds(INFO, PLAN) == pytest.approx(screen * 0.5, rel=0.01)
    assert eta.sound_seconds(INFO) == pytest.approx(sound * 0.5, rel=0.01)


@pytest.mark.models
@pytest.mark.parametrize("ready", [True, False])
def test_sound_time_is_learned_only_when_the_model_was_already_there(tmp_path, synth, monkeypatch, ready):
    from vwlib import sounds
    from vwlib.commands import run_overview
    seen = []
    monkeypatch.setattr(eta, "record_sound", lambda info, actual: seen.append(actual))
    monkeypatch.setattr(sounds, "yamnet_ready", lambda cache: ready)  # 처음 받는 실행은 내려받는 시간이 섞인다
    run_overview(synth(tmp_path / "v.mp4", duration=3), speech="skip")
    assert len(seen) == (1 if ready else 0)
