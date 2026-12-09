import json
import re
import subprocess
import sys
from hashlib import sha256
from pathlib import Path

import pytest
from PIL import Image

from vwlib.commands import run_overview, run_zoom
from vwlib.paths import out_dir_for
from vwlib.report import load_analysis

WATCH = Path(__file__).resolve().parent.parent / "scripts" / "watch.py"


def cli(*args) -> subprocess.CompletedProcess:
    # 하위 프로세스는 환경 변수를 그대로 물려받으므로 VW_OUT_ROOT(conftest가 정한 임시 결과 폴더)도 따라간다
    return subprocess.run([sys.executable, str(WATCH), *map(str, args)], capture_output=True)


def test_overview_end_to_end(tmp_path, synth):
    v = synth(tmp_path / "v.mp4", duration=12, scenes=[(0, (90, 20, 20)), (6, (20, 90, 20))],
              flashes=[(4.0, 4.3, "BANANA")], beeps=[(8.0, 0.5, 1000)])
    r = cli("overview", v, "--speech", "skip")
    assert r.returncode == 0
    tl = (out_dir_for(v) / "timeline.md").read_text("utf-8")
    for h in ["## 장면", "## 화면 변화", "## 작은 변화", "## 사진 사이 변화 의심", "## 소리", "## 대사", "## 사진 목록"]:
        assert h in tl
    files = re.findall(r"[fs]_[\d.\-]+\.jpg", tl)
    assert files
    for f in files:
        assert (out_dir_for(v) / f).exists()


def test_original_untouched(tmp_path, synth):
    v = synth(tmp_path / "v.mp4", duration=3)
    h = sha256(v.read_bytes()).hexdigest()
    cli("overview", v, "--speech", "skip")
    assert sha256(v.read_bytes()).hexdigest() == h


def test_korean_path(tmp_path, synth):
    v = synth(tmp_path / "타임라인 1 (3).mp4", duration=2)
    r = cli("overview", v, "--speech", "skip")
    assert r.returncode == 0 and "timeline.md" in r.stdout.decode("utf-8")


def test_no_audio_overview(tmp_path, synth):
    v = synth(tmp_path / "v.mp4", duration=2, audio=False)
    cli("overview", v)
    assert "소리 없음" in (out_dir_for(v) / "timeline.md").read_text("utf-8")


def test_audio_only_file_exit_2(tmp_path, synth):
    r = cli("overview", synth(tmp_path / "a.m4a", duration=2, video=False))
    assert r.returncode == 2 and "영상 트랙이 없" in r.stderr.decode("utf-8")


def test_speech_deferred_for_long(tmp_path, synth, monkeypatch, capsys):
    monkeypatch.setattr("vwlib.sounds.classify_sounds", lambda *a, **k: [])  # 대사 안내만 본다 (YAMNet 5분은 느리다)
    v = synth(tmp_path / "v.mp4", duration=301, fps=5, size=(160, 90))
    run_overview(v)
    out = capsys.readouterr().out
    assert "listen" in out and "약" in out
    assert "대사: 아직 안 들음" in (out_dir_for(v) / "timeline.md").read_text("utf-8")


def test_speech_failure_is_soft(tmp_path, synth, monkeypatch):
    monkeypatch.setattr("vwlib.speech.transcribe", lambda *a, **k: (_ for _ in ()).throw(ImportError("x")))
    out = run_overview(synth(tmp_path / "v.mp4", duration=2), speech="now")
    assert "듣지 못함" in (out / "timeline.md").read_text("utf-8")


def test_zoom_cap(tmp_path, synth):
    v = synth(tmp_path / "v.mp4", duration=6)
    cli("overview", v, "--speech", "skip")
    s = cli("zoom", v, "0", "4", "--fps", "30").stdout.decode("utf-8")
    assert "36장" in s and "9.0fps" in s and len(list(out_dir_for(v).glob("z_*.jpg"))) == 4


def test_zoom_without_overview(tmp_path, synth):
    s = cli("zoom", synth(tmp_path / "v.mp4", duration=3), "1", "2").stdout.decode("utf-8")
    assert "훑어보기 결과가 없어" in s


def test_zoom_bad_range(tmp_path, synth):
    r = cli("zoom", synth(tmp_path / "v.mp4", duration=3), "2", "1")
    assert r.returncode == 2 and "시작" in r.stderr.decode("utf-8")


@pytest.mark.models
def test_listen_updates_timeline(tmp_path, synth, tts):
    wav = tts("여기서 버튼을 누르세요", tmp_path / "s.wav")
    if wav is None:
        pytest.skip("한국어 음성 합성 없음")
    v = synth(tmp_path / "v.mp4", duration=5, speech=[(1.0, wav)])
    cli("overview", v, "--speech", "skip")
    assert cli("listen", v, "--model", "base").returncode == 0
    assert re.search(r"- \[0:0\d\.\d\] .*버튼", (out_dir_for(v) / "timeline.md").read_text("utf-8"))


def _fake_line():
    from vwlib.speech import Line, Word
    return Line(1.0, 2.0, "여기서 누르세요", [Word(1.0, 1.5, "여기서")])


def test_photo_list_has_time(tmp_path, synth):
    v = synth(tmp_path / "v.mp4", duration=12, scenes=[(0, (90, 20, 20)), (6, (20, 90, 20))])
    cli("overview", v, "--speech", "skip")
    tl = (out_dir_for(v) / "timeline.md").read_text("utf-8")
    assert re.search(r"^- f_[\d.]+\.jpg — \d:\d\d\.\d 장면 \d", tl, re.M)


def test_rerun_keeps_lines(tmp_path, synth, monkeypatch):
    monkeypatch.setattr("vwlib.speech.transcribe", lambda *a, **k: [_fake_line()])
    v = synth(tmp_path / "v.mp4", duration=3)
    run_overview(v, speech="now")
    run_overview(v, speech="skip")
    out = out_dir_for(v)
    assert "여기서 누르세요" in (out / "timeline.md").read_text("utf-8")
    assert (out / "transcript.md").exists()


def test_bad_cache_version_is_none(tmp_path):
    from vwlib.report import load_analysis
    (tmp_path / "cache.json").write_text('{"scenes": []}', "utf-8")
    assert load_analysis(tmp_path) is None
    (tmp_path / "cache.json").write_text('{"version": 99}', "utf-8")
    assert load_analysis(tmp_path) is None


def test_stale_photos_removed(tmp_path, synth):
    v = synth(tmp_path / "v.mp4", duration=3)
    out = out_dir_for(v)
    out.mkdir(parents=True)
    (out / "f_0099.00.jpg").write_bytes(b"x")
    (out / "z_0001.00-0002.00_1.jpg").write_bytes(b"x")
    # 앞선 훑어보기(이전 캐시 버전)가 남긴 사진이라고 캐시에 적혀 있다
    (out / "cache.json").write_text(json.dumps({"version": 1, "images": [{"file": "f_0099.00.jpg"}]}), "utf-8")
    cli("overview", v, "--speech", "skip")
    assert not (out / "f_0099.00.jpg").exists() and (out / "z_0001.00-0002.00_1.jpg").exists()


def test_user_photo_in_custom_out_survives(tmp_path, synth):
    v = synth(tmp_path / "v.mp4", duration=3, audio=False)
    out = tmp_path / "mine"
    out.mkdir()
    (out / "f_mine.jpg").write_bytes(b"x")
    run_overview(v, out, speech="skip")
    run_overview(v, out, speech="skip")  # 두 번째는 첫 번째의 cache.json을 보고 지운다
    assert (out / "f_mine.jpg").exists()
    tl = (out / "timeline.md").read_text("utf-8")
    assert all((out / f).exists() for f in re.findall(r"[fs]_[\d.\-]+\.jpg", tl))  # 방금 쓴 사진은 남는다


def test_fast_pan_overview_has_few_bursts(tmp_path, synth):
    v = synth(tmp_path / "v.mp4", duration=3, audio=False, pan=[(0, 3, (255, 255, 255))])
    data = load_analysis(run_overview(v, tmp_path / "o", speech="skip"))
    assert len(data["bursts"]) <= 4
    assert all(s["end"] - s["start"] > 0.15 for s in data["scenes"])


def test_zoom_few_frames_are_single_photos(tmp_path, synth):
    v = synth(tmp_path / "v.mp4", duration=2, size=(1280, 720), audio=False)
    singles = run_zoom(v, 1.0, 1.0 + 4 / 30)  # 4장 → 한 장씩, 긴 변 768
    assert len(singles) == 4 and all(max(Image.open(p).size) == 768 for p in singles)
    sheets = run_zoom(v, 1.0, 1.0 + 5 / 30)  # 5장 → 모음판 한 장 (칸 320px × 3열)
    assert len(sheets) == 1 and Image.open(sheets[0]).size[0] == 3 * 320


def test_small_section_format():
    from vwlib.report import _small_section
    pick = {"time": 18.2, "scene_index": 0, "reason": "small", "file": "f_0018.20.jpg"}
    assert _small_section({"small": [18.2, 21.9], "picks": [pick]}) == [
        "## 작은 변화 (2곳)", "- 0:18.2 f_0018.20.jpg", "- 0:21.9 (사진 없음)"]
    assert _small_section({"small": [], "picks": []}) == ["## 작은 변화 (0곳)", "- 없음"]
    many = [float(i) for i in range(1, 33)]  # 32곳: 사진 있는 곳만 한 줄씩, 나머지는 한 줄로
    pick = {"time": 5.0, "scene_index": 0, "reason": "small", "file": "f_0005.00.jpg"}
    rows = _small_section({"small": many, "picks": [pick]})
    assert rows[:2] == ["## 작은 변화 (32곳)", "- 0:05.0 f_0005.00.jpg"] and len(rows) == 3
    assert rows[2].startswith("- 사진 없는 곳: 0:01.0 · 0:02.0 · 0:03.0 · 0:04.0 · 0:06.0 · ")
    assert rows[2].endswith(" · 0:32.0")


def test_loud_label_after_quiet():
    from vwlib.report import _sound_section, loud_label
    assert loud_label({"time": 8.0, "rise_db": 81.0, "after_quiet": True}) == "0:08.0 (조용하다가 시작)"
    assert loud_label({"time": 3.0, "rise_db": 14.4}) == "0:03.0 (+14dB)"  # 예전 캐시에는 after_quiet가 없다
    assert loud_label({"time": 3.0, "rise_db": 14.4, "after_quiet": False}, 2) == "0:03.00 (+14dB)"
    data = {"info": {"has_audio": True}, "sound_heard": True, "sounds": [], "sounds_status": "YAMNet",
            "quiet": [], "loud": [{"time": 1.1, "rise_db": 74.0, "after_quiet": True}]}
    assert "- 큰 소리: 0:01.1 (조용하다가 시작)" in _sound_section(data)


def test_small_section_maps_change_to_photo_taken():
    from vwlib.report import _small_section
    pick = {"time": 26.8, "change_time": 26.9, "scene_index": 0, "reason": "small", "file": "f_0026.80.jpg"}
    assert _small_section({"small": [26.9], "picks": [pick]})[1] == "- 0:26.9 f_0026.80.jpg"


def test_small_section_names_photo_that_shows_the_change():
    from vwlib.report import _small_section
    scene = {"time": 37.3, "scene_index": 5, "reason": "scene", "small_seen": [37.2], "file": "f_0037.30.jpg"}
    assert _small_section({"small": [37.2, 40.0], "picks": [scene]})[1:] == [
        "- 0:37.2 f_0037.30.jpg", "- 0:40.0 (사진 없음)"]


def test_scene_table_shows_sheet_for_covered_scene():
    from vwlib.report import _scene_section
    data = {"scenes": [{"start": 0.0, "end": 2.7}, {"start": 2.7, "end": 20.0}],
            "picks": [{"time": 3.0, "scene_index": 1, "reason": "scene", "file": "f_0003.00.jpg"}],
            "bursts": [{"start": 0.0, "end": 2.75, "file": "s_0000.00-0002.75.jpg"}], "covered_scenes": [0]}
    rows = _scene_section(data)
    assert rows[3] == "| 1 | 0:00.0–0:02.7 | 2.7초 | s_0000.00-0002.75.jpg |"
    assert rows[4].endswith("| f_0003.00.jpg |")  # 모음판과 조금 겹쳐도 맡긴 장면이 아니면 그대로


def test_hint_section_lists_unpictured_flickers():
    from vwlib.report import _hint_section
    assert _hint_section({"hints": [], "unpictured_flickers": [4.0]}) == [
        "## 사진 사이 변화 의심", "- 0:04.0 (사진 사이에 잠깐 나타남 — zoom 추천)"]
    rows = _hint_section({"hints": [1.5], "unpictured_flickers": [float(i) for i in range(25)]})
    assert rows[3] == "- 0:01.5 (압축 정보만 튐 — zoom 추천)"  # 시간순으로 섞는다
    assert len(rows) == 1 + 20 + 1 and rows[-1].startswith("- 외 6곳")


def test_photo_notes_for_new_reasons():
    from vwlib.commands import _pick_note
    from vwlib.picker import Pick
    assert _pick_note(Pick(18.2, 0, "small")) == "0:18.2 작은 변화 (글자·숫자 등)"
    assert _pick_note(Pick(4.03, 0, "flicker")) == "0:04.0 사진 사이에 잠깐 나타난 변화"


def test_zoom_fps_zero_exit_2(tmp_path, synth):
    r = cli("zoom", synth(tmp_path / "v.mp4", duration=3), "0", "1", "--fps", "0")
    assert r.returncode == 2 and "fps" in r.stderr.decode("utf-8")


def test_zoom_head_line_first(tmp_path, synth):
    s = cli("zoom", synth(tmp_path / "v.mp4", duration=3), "1", "9").stdout.decode("utf-8")
    lines = s.splitlines()
    assert lines[0].startswith("구간 ") and "넘어서" in lines[1]


def _damage(path: Path, kind: str, index: int, n: int = 40) -> None:
    """kind 트랙의 index번째 패킷 안쪽 n바이트를 뒤집는다 (파일 중간이 깨진 영상)."""
    import av
    with av.open(str(path)) as c:
        stream = c.streams.video[0] if kind == "video" else c.streams.audio[0]
        pk = [(p.pos, p.size) for p in c.demux(stream) if p.size][index]
    data = bytearray(path.read_bytes())
    for k in range(min(n, pk[1] // 2)):
        data[pk[0] + pk[1] // 3 + k] ^= 0xFF
    path.write_bytes(bytes(data))


def test_damaged_packets_are_skipped(tmp_path, synth):
    v = synth(tmp_path / "v.mp4", duration=6, scenes=[(0, (200, 0, 0)), (3, (0, 200, 0))],
              beeps=[(2.0, 0.5, 1000)])
    _damage(v, "video", 40)  # 1.33초 근처 영상 패킷
    _damage(v, "audio", 100)  # 2.3초 근처 소리 패킷 (파일 가운데)
    r = cli("overview", v, "--speech", "skip")
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")[-500:]
    out = r.stdout.decode("utf-8")
    assert re.search(r"손상된 부분 \d+곳은 건너뛰었어요", out)
    tl = (out_dir_for(v) / "timeline.md").read_text("utf-8")
    assert "장면 (2개)" in tl and "소리 종류: YAMNet" in tl
    z = cli("zoom", v, "1.2", "1.5")
    assert z.returncode == 0 and "구간 " in z.stdout.decode("utf-8")


def test_phone_like_clip(tmp_path, synth):
    # 휴대폰 영상: HEVC 10비트 HLG, 세로(회전 정보 90도), 프레임 간격이 들쭉날쭉한 VFR
    import numpy as np
    v = synth(tmp_path / "p.mp4", duration=8, phone=True, rotate=90,
              scenes=[(0, (200, 40, 40)), (3, (40, 160, 60)), (6, (50, 60, 200))],
              flashes=[(4.2, 4.5, "BANANA")])
    out = run_overview(v, speech="skip")
    d = load_analysis(out)
    assert (d["info"]["width"], d["info"]["height"]) == (360, 640)
    assert [s["start"] for s in d["scenes"]] == pytest.approx([0, 3, 6], abs=0.15)
    assert any(4.2 <= im["start"] <= 4.5 for im in d["images"])  # 0.3초짜리 글자도 사진에 담긴다
    first = Image.open(out / d["images"][0]["file"])
    assert first.size == (360, 640)
    r, g, b = np.asarray(first.convert("RGB"))[100:-100, 60:-60].reshape(-1, 3).mean(0)
    assert r > 150 and g < 90 and b < 90  # 10비트 HLG도 빨강은 빨강으로 보인다


def test_damage_between_keyframes_is_counted_once(tmp_path, synth, monkeypatch, capsys):
    # 20분 넘는 영상은 키프레임만 풀지만, 훑기 단계가 모든 패킷을 디코더에 넣으므로 키프레임 사이가 깨져도 잡힌다.
    # 사진 단계가 같은 패킷을 다시 만나도 더하지 않아 한 곳으로 센다.
    from vwlib.motion import AnalysisPlan
    monkeypatch.setattr("vwlib.commands.analysis_plan", lambda duration, fps: AnalysisPlan(0, True))
    v = synth(tmp_path / "v.mp4", duration=12, scenes=[(0, (200, 0, 0)), (6, (0, 200, 0))])
    _damage(v, "video", 40)  # 1.33초 근처, 첫 키프레임 뒤
    run_overview(v, speech="skip")
    assert "손상된 부분 1곳은 건너뛰었어요" in capsys.readouterr().out


def test_hint_cap():
    from vwlib.report import _hint_section
    rows = _hint_section({"hints": [float(i) for i in range(25)]})
    assert len(rows) == 1 + 20 + 1 and rows[-1].startswith("- 외 5곳")


def _boom(exc):
    def raise_(*a, **k):
        raise exc
    return raise_


def test_sound_stage_failure_keeps_visual_results(tmp_path, synth, monkeypatch, capsys):
    import watch
    monkeypatch.setattr("vwlib.audio.load_audio", _boom(MemoryError("no room for audio")))
    v = synth(tmp_path / "v.mp4", duration=6, scenes=[(0, (200, 0, 0)), (3, (0, 200, 0))])
    assert watch.main(["overview", str(v), "--speech", "auto"]) == 0
    out = out_dir_for(v)
    data = load_analysis(out)
    assert len(data["scenes"]) == 2 and data["images"]
    assert all((out / im["file"]).exists() for im in data["images"])
    assert data["sounds_status"] == "듣지 못함 (MemoryError: no room for audio)"
    tl = (out / "timeline.md").read_text("utf-8")
    assert "소리 종류: 듣지 못함 (MemoryError" in tl
    assert "큰 소리: 없음" not in tl  # 재지 못한 것을 "없음"이라고 쓰지 않는다


def test_visual_timeline_is_written_before_sound(tmp_path, synth, monkeypatch):
    seen = {}

    def peek(*a, **k):  # 소리 단계가 시작할 때 이미 화면 결과가 있어야 한다
        out = out_dir_for(v)
        seen["cache"] = load_analysis(out)
        seen["timeline"] = (out / "timeline.md").read_text("utf-8")
        raise RuntimeError("stop")
    monkeypatch.setattr("vwlib.audio.load_audio", peek)
    v = synth(tmp_path / "v.mp4", duration=3)
    run_overview(v, speech="skip")
    assert seen["cache"]["images"] and "## 사진 목록" in seen["timeline"]
    assert "## 소리\n- 아직 안 들음" in seen["timeline"]


def test_failed_relisten_keeps_earlier_transcript(tmp_path, synth, monkeypatch):
    from vwlib.commands import run_listen
    monkeypatch.setattr("vwlib.speech.transcribe", lambda *a, **k: [_fake_line()])
    v = synth(tmp_path / "v.mp4", duration=3)
    run_overview(v, speech="now")
    first = load_analysis(out_dir_for(v))["speech_status"]
    monkeypatch.setattr("vwlib.speech.transcribe", _boom(RuntimeError("download failed")))
    out = run_listen(v, "small")
    data = load_analysis(out)
    assert [ln["text"] for ln in data["lines"]] == ["여기서 누르세요"]
    assert (out / "transcript.md").read_text("utf-8").strip() == "- [0:01.0] 여기서 누르세요"
    assert data["speech_status"] == f"{first} (small 실패: RuntimeError: download failed)"
    assert "여기서 누르세요" in (out / "timeline.md").read_text("utf-8")


def test_kept_failure_does_not_hide_listen_hint(tmp_path, synth, monkeypatch, capsys):
    monkeypatch.setattr("vwlib.commands.SPEECH_INLINE_MAX_SEC", 1)
    monkeypatch.setattr("vwlib.speech.transcribe", _boom(ImportError("x")))
    v = synth(tmp_path / "v.mp4", duration=2)
    run_overview(v, speech="now")
    assert load_analysis(out_dir_for(v))["speech_status"].startswith("듣지 못함")
    capsys.readouterr()
    run_overview(v)  # 1초 넘는 영상 → 대사는 백그라운드 안내
    assert "백그라운드로 실행하세요" in capsys.readouterr().out
    assert "대사: 아직 안 들음" in (out_dir_for(v) / "timeline.md").read_text("utf-8")


def test_listen_hint_is_safe_for_bash(tmp_path, synth, monkeypatch, capsys):
    import shlex
    monkeypatch.setattr("vwlib.commands.SPEECH_INLINE_MAX_SEC", 1)
    v = synth(tmp_path / "it's $HOME `x`.mp4", duration=2)
    run_overview(v)
    line = next(ln for ln in capsys.readouterr().out.splitlines() if "listen" in ln)
    cmd = line.split("실행하세요: ", 1)[1].rsplit("  (whisper", 1)[0]
    assert "'" + str(v).replace("'", "'\\''") + "'" in cmd  # 작은따옴표 안에서는 $와 `가 그대로다
    args = shlex.split(cmd)
    assert args[2:] == ["listen", str(v)] and args[0] == sys.executable


def test_zoom_removes_stale_files_of_same_range(tmp_path, synth):
    v = synth(tmp_path / "v.mp4", duration=2, audio=False)
    first = run_zoom(v, 1.0, 1.0 + 4 / 30)  # 4장 → z_…_1 ~ _4
    assert len(first) == 4
    again = run_zoom(v, 1.0, 1.0 + 4 / 30, fps=10)  # 같은 구간을 2장으로
    left = sorted(p.name for p in out_dir_for(v).glob("z_*.jpg"))
    assert left == sorted(p.name for p in again) and len(again) < 4


def test_cache_write_is_atomic(tmp_path, monkeypatch):
    from vwlib.report import save_analysis
    save_analysis(tmp_path, {"scenes": [1]})
    real = Path.write_text

    def torn(self, text, *a, **k):  # 쓰다가 멈춘다 (디스크 가득, 강제 종료)
        real(self, text[:5], *a, **k)
        raise OSError("disk full")
    monkeypatch.setattr(Path, "write_text", torn)
    with pytest.raises(OSError):
        save_analysis(tmp_path, {"scenes": [2]})
    monkeypatch.undo()
    assert load_analysis(tmp_path)["scenes"] == [1]  # 앞선 캐시가 그대로 남는다


def test_overview_of_duration_less_webm_finds_cut(tmp_path):
    from synth import make_live_webm
    v = make_live_webm(tmp_path / "live.webm", duration=3, scenes=[(0, (200, 0, 0)), (1.5, (0, 200, 0))])
    data = load_analysis(run_overview(v, tmp_path / "o", speech="skip"))
    assert [round(s["start"], 1) for s in data["scenes"]] == [0.0, 1.5]
    assert abs(data["scenes"][-1]["end"] - 3.0) <= 0.1 and abs(data["info"]["duration"] - 3.0) <= 0.1


def test_info_prints_basics_and_eta(tmp_path, synth):
    r = cli("info", synth(tmp_path / "v.mp4", duration=6))
    assert r.returncode == 0
    out = r.stdout.decode("utf-8").splitlines()
    assert out[0].endswith("길이 0:06.0 · 640×360 · 30fps · 소리 있음 · 화면 비교: 초당 10장")
    assert re.fullmatch(r"예상 시간: 약 \d+초 \(대사 받아 적기\(whisper \w+\) 포함\)", out[1])
    assert len(out) == 2 and not out_dir_for(synth(tmp_path / "w.mp4", duration=1)).exists()  # 결과 폴더를 만들지 않는다


def test_overview_prints_eta_first(tmp_path, synth, capsys):
    run_overview(synth(tmp_path / "v.mp4", duration=2, audio=False), speech="skip")
    out = capsys.readouterr().out.splitlines()
    assert "화면 비교: 초당 10장" in out[0] and "소리 없음" in out[0]
    assert re.fullmatch(r"예상 시간: 약 \d+초", out[1]) and out[2].startswith("장면 ")


def test_eta_grows_with_frames_and_crosses_two_minutes():
    from vwlib.eta import overview_seconds
    from vwlib.motion import analysis_plan
    from vwlib.probe import VideoInfo

    def eta(sec, w, h, fps=30, audio=True, model=None):
        info = VideoInfo(Path("x.mp4"), sec, fps, w, h, audio, 0.0)
        return overview_seconds(info, analysis_plan(sec, fps), model)
    assert eta(60, 1280, 720) < 30  # 1분짜리는 금방 끝난다
    assert eta(60, 1280, 720) < eta(60, 1920, 1080) < eta(60, 1920, 1080, fps=60)
    assert eta(60, 1280, 720, model="small") > eta(60, 1280, 720, model="base") > eta(60, 1280, 720)
    assert eta(20 * 60, 1920, 1080) > 120  # 20분 1080p는 백그라운드로 돌릴 길이
    assert eta(3600, 1920, 1080) < eta(1200, 1920, 1080, fps=60)  # 키프레임만 보는 1시간보다 모든 프레임을 보는 20분 60fps가 길다
