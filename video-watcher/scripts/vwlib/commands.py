"""overview / listen / zoom 명령. 분석 모듈을 이어 붙이고 결과 파일을 쓴다."""
from __future__ import annotations

import math
import sys
import time
from dataclasses import asdict
from pathlib import Path

import numpy as np

from . import audio as audio_mod, eta, sounds, speech as speech_mod  # 인자 이름 speech와 겹치지 않게 별칭
from .motion import (analysis_plan, detect_events, detect_flickers, detect_scenes, detect_small_changes,
                     gap_hints, measure_motion, small_change_shot)
from .paths import cache_root, out_dir_for
from .picker import image_budget, pick_frames
from .probe import DecodeStats, VideoError, VideoInfo, probe
from .render import fit, fmt_time, grab_frames, make_sheet, stamp
from .report import (SHEET_ORDER, load_analysis, loud_label, previous_images, save_analysis, write_timeline,
                     write_transcript)

PENDING = "아직 안 들음"
NO_SOUND = "듣지 못함 (소리 없음)"
SPEECH_INLINE_MAX_SEC = 300
PHOTO_SIDE = 768
JPEG_QUALITY = 85
ZOOM_MAX_FRAMES = 36
SHEET_CELLS = 9
ZOOM_SINGLE_MAX = 4  # zoom 프레임이 이 이하면 모음판 대신 한 장씩 (자막 같은 작은 글자가 읽히게)
BIN_CHOICES = (0.5, 1, 2, 5, 10, 30, 60)
WATCH_PY = Path(__file__).resolve().parent.parent / "watch.py"

NOTE_BY_REASON = {"event": "잠깐 나타난 변화", "flicker": "사진 사이에 잠깐 나타난 변화",
                  "small": "작은 변화 (글자·숫자 등)"}


def _why(e: Exception) -> str:
    text = (str(e).strip().splitlines() or [""])[0][:80]
    name = type(e).__name__
    return f"{name}: {text}" if text else name


def _fail(e: Exception) -> str:
    return f"듣지 못함 ({_why(e)})"


def _sh(s) -> str:
    """bash용 작은따옴표 인용. 안에서는 $, `, \\가 그대로이고 '만 '\\''로 바꾼다."""
    return "'" + str(s).replace("'", "'\\''") + "'"


def _bin_seconds(duration: float) -> float:
    want = max(0.5, duration / 120)
    return next((b for b in BIN_CHOICES if b >= want - 1e-9), BIN_CHOICES[-1])


def _motion_bins(track, duration: float, bin_sec: float) -> list[float]:
    bins = np.zeros(max(1, math.ceil(duration / bin_sec - 1e-9)))
    for t, v in zip(track.times, track.local_diff):
        i = min(max(int(t // bin_sec), 0), len(bins) - 1)
        bins[i] = max(bins[i], float(v))
    return [round(float(v), 4) for v in bins]


def _save_jpg(img, path: Path) -> None:
    img.convert("RGB").save(path, "JPEG", quality=JPEG_QUALITY)


def _pick_note(p) -> str:
    at = fmt_time(p.time)
    if p.reason == "scene":
        return f"{at} 장면 {p.scene_index + 1}"
    if p.reason == "long":
        return f"{at} 장면 {p.scene_index + 1} 계속"
    return f"{at} {NOTE_BY_REASON.get(p.reason, p.reason)}"


def _photo(img, t: float):
    return stamp(fit(img.convert("RGB"), PHOTO_SIDE), t)


def _write_photos(info: VideoInfo, sel, out: Path) -> tuple[list[dict], list[dict], list[dict]]:
    wanted = [(p.time, "pick", i) for i, p in enumerate(sel.picks)]
    for j, b in enumerate(sel.bursts):
        wanted += [(t, "burst", (j, n)) for n, t in enumerate(b.times)]
    wanted.sort(key=lambda w: w[0])
    grabbed = grab_frames(info, [w[0] for w in wanted])

    pick_img: dict[int, tuple[float, object]] = {}
    burst_img: dict[int, list] = {}
    for (_, kind, key), got in zip(wanted, grabbed):
        if kind == "pick":
            pick_img[key] = got
        else:
            burst_img.setdefault(key[0], []).append(got)

    picks, bursts, images = [], [], []
    for i, p in enumerate(sel.picks):
        if i not in pick_img:
            continue
        t, img = pick_img[i]
        name = f"f_{p.time:07.2f}.jpg"
        _save_jpg(_photo(img, t), out / name)
        picks.append({**asdict(p), "file": name})
        images.append({"file": name, "start": p.time, "end": p.time, "note": _pick_note(p)})
    for j, b in enumerate(sel.bursts):
        frames = burst_img.get(j)
        if not frames:
            continue
        name = f"s_{b.start:07.2f}-{b.end:07.2f}.jpg"
        _save_jpg(make_sheet(frames), out / name)
        bursts.append({**asdict(b), "file": name})
        images.append({"file": name, "start": b.start, "end": b.end,
                       "note": f"모음판 {len(frames)}장 {fmt_time(b.start)}–{fmt_time(b.end)} ({SHEET_ORDER})"})
    images.sort(key=lambda im: im["start"])
    return picks, bursts, images


def _analyze_sound(info: VideoInfo, data: dict, stats: DecodeStats) -> np.ndarray | None:
    """소리 단계 전체(읽기·크기·종류). 어디서 실패해도 '듣지 못함 (이유)'만 남기고 계속한다 (메모리 부족 포함).
    소리를 읽었으면 그 소리를 돌려준다 (대사에 쓴다)."""
    data.update(loud=[], quiet=[], sounds=[], sound_heard=False)
    try:
        audio = audio_mod.load_audio(info, stats)
    except Exception as e:
        data["sounds_status"] = _fail(e)
        return None
    if audio is None:
        data["sounds_status"] = NO_SOUND
        return None
    try:
        loud, quiet = audio_mod.loudness(audio)
        data.update(loud=[asdict(m) for m in loud], quiet=[asdict(q) for q in quiet], sound_heard=True)
        model_dir = sounds.ensure_yamnet(cache_root())
        data["sounds"] = [asdict(s) for s in sounds.classify_sounds(audio, model_dir)]
        data["sounds_status"] = "YAMNet"
    except Exception as e:
        data["sounds_status"] = _fail(e)
    return audio


def _speech_failed(data: dict, model: str, e: Exception) -> None:
    """받아 적기가 실패해도 앞서 받아 둔 whisper 결과는 지키고, 실패는 상태에 덧붙인다."""
    if data["speech_status"].startswith("whisper"):
        kept = data["speech_status"].split(" (", 1)[0]  # 'whisper base'
        data["speech_status"] = f"{kept} ({model} 실패: {_why(e)})"
    else:
        data["lines"], data["speech_status"] = [], _fail(e)


def _transcribe_into(data: dict, audio: np.ndarray, model: str) -> None:
    try:
        lines = speech_mod.transcribe(audio, model, cache_root())
    except Exception as e:  # 대사를 못 받아도 나머지는 계속한다
        _speech_failed(data, model, e)
        return
    data["lines"], data["speech_status"] = [asdict(ln) for ln in lines], f"whisper {model}"


def _write_all(out: Path, data: dict) -> Path:
    save_analysis(out, data)
    write_transcript(out, data)
    return write_timeline(out, data)


def _inline_speech(info: VideoInfo, mode: str) -> bool:
    return mode == "now" or (mode == "auto" and info.duration <= SPEECH_INLINE_MAX_SEC)


def _head_lines(info: VideoInfo, plan, mode: str) -> list[str]:
    """영상 기본 정보 한 줄과 예상 시간 한 줄 (info 명령, overview 첫머리)."""
    compare = "키프레임만" if plan.keyframes_only else f"초당 {plan.sample_fps:g}장"
    first = (f"{Path(info.path).name}: 길이 {fmt_time(info.duration)} · {info.width}×{info.height} · "
             f"{info.fps:.0f}fps · {'소리 있음' if info.has_audio else '소리 없음'} · 화면 비교: {compare}")
    model = None
    if info.has_audio and _inline_speech(info, mode):
        model = speech_mod.choose_model(info.duration, speech_mod.free_memory_gb())
    sec = eta.overview_seconds(info, plan, model)
    second = f"예상 시간: 약 {max(5, 5 * math.ceil(sec / 5))}초"
    if model:
        second += f" (대사 받아 적기(whisper {model}) 포함)"
    elif info.has_audio:
        second += " (대사는 빼고)"
    return [first, second]


def run_info(video: Path, speech: str = "auto") -> None:
    """영상을 풀지 않고 기본 정보와 overview 예상 시간만 출력한다."""
    info = probe(Path(video))
    for line in _head_lines(info, analysis_plan(info.duration, info.fps), speech):
        print(line)


def run_overview(video: Path, out: Path | None = None, speech: str = "auto",
                 budget: int | None = None) -> Path:
    mode = speech
    info = probe(Path(video))
    out = Path(out) if out else out_dir_for(video)
    out.mkdir(parents=True, exist_ok=True)

    plan = analysis_plan(info.duration, info.fps)
    for line in _head_lines(info, plan, mode):
        print(line, flush=True)  # 백그라운드로 돌려도 예상 시간이 바로 보이게
    started = time.perf_counter()
    track = measure_motion(info, plan)
    scenes = detect_scenes(track, info.duration)
    events = detect_events(track)
    small = detect_small_changes(track)
    flickers = detect_flickers(track)
    hints = gap_hints(track)
    sel = pick_frames(track, scenes, events, info.duration, budget or image_budget(info.duration),
                      small=small, flickers=flickers, small_shots=[small_change_shot(track, t) for t in small])
    stale = previous_images(out)  # 앞선 훑어보기가 쓴 사진만 지운다 (--out 폴더의 다른 파일은 건드리지 않는다)
    previous = load_analysis(out)  # 새 결과를 쓰기 전에 앞선 대사를 읽어 둔다
    picks, bursts, images = _write_photos(info, sel, out)
    eta.record_screen(info, plan, time.perf_counter() - started)  # 다음 예상 시간을 이 PC 속도에 맞춘다
    for name in stale - {im["file"] for im in images}:
        (out / name).unlink(missing_ok=True)
    bin_sec = _bin_seconds(info.duration)

    data = {
        "info": {**asdict(info), "path": str(info.path)}, "plan": asdict(plan),
        "scenes": [asdict(s) for s in scenes], "events": events, "picks": picks, "bursts": bursts,
        "unpictured_scenes": sel.unpictured_scenes, "small": small, "flickers": flickers,
        "unpictured_small": sel.unpictured_small, "unpictured_flickers": sel.unpictured_flickers,
        "covered_scenes": sel.covered_scenes,
        "motion_bins": _motion_bins(track, info.duration, bin_sec), "bin_seconds": bin_sec,
        "hints": hints, "images": images, "lines": [], "speech_status": PENDING,
        "loud": [], "quiet": [], "sounds": [], "sounds_status": PENDING, "sound_heard": False,
    }
    if info.has_audio and previous and previous["speech_status"].startswith("whisper"):
        data["lines"], data["speech_status"] = previous["lines"], previous["speech_status"]  # listen 결과를 지킨다
    timeline = _write_all(out, data)  # 화면 결과를 소리보다 먼저 남긴다 (소리 단계가 죽어도 남는다)
    print(f"장면 {len(scenes)}개, 사진 {len(images)}장", flush=True)

    stats = DecodeStats()
    ready, started = sounds.yamnet_ready(cache_root()), time.perf_counter()
    audio = _analyze_sound(info, data, stats)
    if ready and data["sounds_status"] == "YAMNet":  # 처음 받는 시간이나 실패한 실행은 배우지 않는다
        eta.record_sound(info, time.perf_counter() - started)
    if audio is None and not data["speech_status"].startswith("whisper"):  # 앞서 받아 둔 대사는 지킨다
        data["speech_status"] = data["sounds_status"]  # 소리 없음 또는 듣지 못함 (이유)
    timeline = _write_all(out, data)
    damaged = track.skipped + stats.skipped
    if damaged:
        print(f"손상된 부분 {damaged}곳은 건너뛰었어요")

    inline = _inline_speech(info, mode)
    if inline and audio is not None:
        _transcribe_into(data, audio, speech_mod.choose_model(info.duration, speech_mod.free_memory_gb()))
        timeline = _write_all(out, data)
        print(f"대사: {data['speech_status']}")
    elif mode == "auto" and audio is not None and data["speech_status"] == PENDING:
        model = speech_mod.choose_model(info.duration, speech_mod.free_memory_gb())
        minutes = max(1, math.ceil(speech_mod.estimate_seconds(info.duration, model) / 60))
        print(f"대사는 아직 안 들었어요. 백그라운드로 실행하세요: {_sh(sys.executable)} {_sh(WATCH_PY)} "
              f"listen {_sh(info.path)}  (whisper {model}, 약 {minutes}분)")
    print(timeline)
    return out


def run_listen(video: Path, model: str | None = None) -> Path:
    video = Path(video)
    info = probe(video)
    out = out_dir_for(video)
    data = load_analysis(out)
    if data is None:
        run_overview(video, speech="skip")
        data = load_analysis(out)
    model = model or speech_mod.choose_model(info.duration, speech_mod.free_memory_gb())
    try:
        audio = audio_mod.load_audio(info)
    except Exception as e:  # 소리를 못 읽어도 앞서 받아 둔 대사는 지킨다
        _speech_failed(data, model, e)
    else:
        if audio is None:
            data["lines"], data["speech_status"] = [], NO_SOUND
        else:
            _transcribe_into(data, audio, model)
    timeline = _write_all(out, data)
    print(f"대사: {data['speech_status']} ({len(data['lines'])}줄)")
    print(timeline)
    return out


def _zoom_plan(start: float, end: float, fps: float, video_fps: float) -> tuple[int, float, int]:
    """(프레임 수, 실제 fps, 요청한 프레임 수)."""
    eff = min(fps, video_fps) if video_fps > 0 else fps
    wanted = max(1, round((end - start) * eff))
    if wanted > ZOOM_MAX_FRAMES:
        return ZOOM_MAX_FRAMES, ZOOM_MAX_FRAMES / (end - start), wanted
    return wanted, eff, wanted


def run_zoom(video: Path, start: float, end: float, fps: float = 30.0) -> list[Path]:
    video = Path(video)
    if fps <= 0:
        raise VideoError("fps는 0보다 커야 해요")
    if start < 0 or start >= end:
        raise VideoError("시작 시각이 끝 시각보다 앞이어야 해요")
    info = probe(video)
    notice = None
    if end > info.duration:
        end = info.duration
        notice = f"끝 시각이 영상 길이({fmt_time(end, 2)})를 넘어서 길이까지만 봤어요"
    if start >= end:
        raise VideoError(f"시작 시각이 영상 길이({fmt_time(info.duration, 2)}) 안이어야 해요")

    n, used_fps, wanted = _zoom_plan(start, end, fps, info.fps)
    times = [min(start + i / used_fps, end) for i in range(n)]
    frames = grab_frames(info, times)
    out = out_dir_for(video)
    out.mkdir(parents=True, exist_ok=True)

    if len(frames) <= ZOOM_SINGLE_MAX:
        images = [_photo(img, t) for t, img in frames]
    else:
        images = [make_sheet(frames[k:k + SHEET_CELLS]) for k in range(0, len(frames), SHEET_CELLS)]
    prefix = f"z_{start:07.2f}-{end:07.2f}_"
    for old in out.glob(prefix + "*.jpg"):  # 같은 구간을 앞서 더 많이 뽑았으면 남는 _k 사진을 지운다
        old.unlink(missing_ok=True)
    sheets: list[Path] = []
    for k, img in enumerate(images, 1):
        path = out / f"{prefix}{k}.jpg"
        _save_jpg(img, path)
        sheets.append(path)

    head = f"구간 {fmt_time(start, 2)}–{fmt_time(end, 2)} · {min(fps, info.fps or fps):g}fps → {n}장"
    if wanted > n:
        head += f" (요청 {wanted}장, 상한 {ZOOM_MAX_FRAMES}장이라 {used_fps:.1f}fps로 낮춤)"
    print(head)
    if notice:
        print(notice)
    for p in sheets:
        print(p)
    _print_context(load_analysis(out), start, end)
    return sheets


def _print_context(data: dict | None, start: float, end: float) -> None:
    if data is None:
        print("훑어보기 결과가 없어 대사와 소리는 빼고 보여 줘요")
        return
    lines = [ln for ln in data["lines"] if ln["end"] >= start and ln["start"] <= end]
    if lines:
        print("대사:")
        for ln in lines:
            print(f"- [{fmt_time(ln['start'], 2)}–{fmt_time(ln['end'], 2)}] {ln['text']}")
            if ln["words"]:
                print("  단어: " + " · ".join(f"{fmt_time(w['start'], 2)} {w['text']}" for w in ln["words"]))
    elif data["speech_status"].startswith("whisper"):
        print("대사: 이 구간에는 없어요")
    else:
        print(f"대사: {data['speech_status']}")
    if data.get("sound_heard", True):
        loud = [m for m in data["loud"] if start <= m["time"] <= end]
        print("큰 소리: " + (" · ".join(loud_label(m, 2) for m in loud) or "없음"))
    else:  # 소리를 못 읽었으면 "없음"이 아니라 그 이유를 말한다
        print(f"큰 소리: {data['sounds_status']}")
    kinds = [s for s in data["sounds"] if s["end"] >= start and s["start"] <= end]
    if kinds:
        print("소리 종류: " + " · ".join(
            f"{fmt_time(s['start'])}–{fmt_time(s['end'])} {s['label']} ({s['prob']:.2f}{', 짐작' if s['guess'] else ''})"
            for s in kinds))
    else:
        print(f"소리 종류: {'없음' if data['sounds_status'] == 'YAMNet' else data['sounds_status']}")
