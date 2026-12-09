"""분석 결과를 cache.json, timeline.md, transcript.md로 쓴다. 분석은 하지 않는다."""
from __future__ import annotations

import json
import os
from pathlib import Path

from .render import fmt_time

BARS = "▁▂▃▄▅▆▇█"
BAR_ROW = 20
MAX_INLINE_LINES = 60
MAX_HINTS = 20
MAX_SMALL_LINES = 30
CACHE_VERSION = 2
SHEET_ORDER = "왼쪽 위→오른쪽 아래"


def save_analysis(out: Path, data: dict) -> None:
    """임시 파일에 다 쓴 뒤 바꿔 끼운다. 쓰다가 멈춰도 앞선 cache.json은 깨지지 않는다."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    text = json.dumps({"version": CACHE_VERSION, **data}, ensure_ascii=False, indent=1)
    tmp = out / "cache.json.tmp"
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, out / "cache.json")
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def load_analysis(out: Path) -> dict | None:
    try:
        data = json.loads((Path(out) / "cache.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("version") != CACHE_VERSION:
        return None
    return data


def previous_images(out: Path) -> set[str]:
    """앞선 훑어보기가 cache.json에 적어 둔 사진 이름. 캐시 버전과 상관없이 읽는다 (지울 사진을 알려고)."""
    try:
        data = json.loads((Path(out) / "cache.json").read_text(encoding="utf-8"))
        names = {im["file"] for im in data["images"]}
    except (OSError, ValueError, KeyError, TypeError):
        return set()
    return {n for n in names if isinstance(n, str) and n == Path(n).name
            and n.startswith(("f_", "s_")) and n.endswith(".jpg")}


def sparkline(values: list[float], top: float = 0.2) -> str:
    chars = []
    for v in values:
        level = int(min(max(v, 0.0) / top, 1.0) * len(BARS))
        chars.append(BARS[min(level, len(BARS) - 1)])
    return "".join(chars)


def _range(a: float, b: float) -> str:
    return f"{fmt_time(a)}–{fmt_time(b)}"


def _scene_section(data: dict) -> list[str]:
    scenes = data["scenes"]
    files: dict[int, list[str]] = {}
    for p in data["picks"]:
        files.setdefault(p["scene_index"], []).append(p["file"])
    for k in data.get("covered_scenes", []):  # 모음판이 사진 몫을 하는 장면
        sc = scenes[k]
        files.setdefault(k, []).extend(
            b["file"] for b in data["bursts"] if b["start"] < sc["end"] and b["end"] > sc["start"])
    rows = [f"## 장면 ({len(scenes)}개)", "| # | 시간 | 길이 | 사진 |", "|---|---|---|---|"]
    for k, sc in enumerate(scenes):
        pics = ", ".join(files[k]) if k in files else "(사진 없음 — zoom으로 보기)"
        rows.append(f"| {k + 1} | {_range(sc['start'], sc['end'])} | {sc['end'] - sc['start']:.1f}초 | {pics} |")
    return rows


def _motion_section(data: dict) -> list[str]:
    bin_sec = data["bin_seconds"]
    bins = data["motion_bins"]
    rows = [f"## 화면 변화 (1칸 = {bin_sec:g}초)"]
    for i in range(0, len(bins), BAR_ROW):
        rows.append(f"{fmt_time(i * bin_sec, 0)} {sparkline(bins[i:i + BAR_ROW])}")
    return rows


def _small_section(data: dict) -> list[str]:
    small = data["small"]
    # 자막이 사라진 변화는 앞 샘플을 찍으므로, 변화 시각(change_time)으로 사진을 찾는다
    files = {round(p.get("change_time", p["time"]), 3): p["file"] for p in data["picks"] if p["reason"] == "small"}
    # 작은 변화 사진 대신 장면 사진 등이 같은 그림을 보여 주면 그 사진을 댄다
    files.update({round(t, 3): p["file"] for p in data["picks"] for t in p.get("small_seen", [])})
    rows = [f"## 작은 변화 ({len(small)}곳)"]
    if not small:
        return rows + ["- 없음"]
    if len(small) <= MAX_SMALL_LINES:
        return rows + [f"- {fmt_time(t)} {files.get(round(t, 3), '(사진 없음)')}" for t in small]
    rows += [f"- {fmt_time(t)} {files[round(t, 3)]}" for t in small if round(t, 3) in files]
    rest = [fmt_time(t) for t in small if round(t, 3) not in files]
    if rest:
        rows.append("- 사진 없는 곳: " + " · ".join(rest))
    return rows


def _hint_section(data: dict) -> list[str]:
    rows = ["## 사진 사이 변화 의심"]
    # 사진이 없는 "잠깐 나타남"과, 키프레임만 본 영상의 압축 정보 단서(그 밖에는 비어 있다)
    items = sorted([(t, "사진 사이에 잠깐 나타남") for t in data.get("unpictured_flickers", [])]
                   + [(t, "압축 정보만 튐") for t in data["hints"]])
    rows += [f"- {fmt_time(t)} ({why} — zoom 추천)" for t, why in items[:MAX_HINTS]] or ["- 없음"]
    if len(items) > MAX_HINTS:
        rows.append(f"- 외 {len(items) - MAX_HINTS}곳 (zoom으로 구간을 직접 보세요)")
    return rows


def loud_label(m: dict, digits: int = 1) -> str:
    """큰 소리 한 곳. 조용하다가 난 소리는 커진 폭이 바닥(−90dB)부터 재져 숫자가 뜻이 없으니 말로 쓴다."""
    if m.get("after_quiet"):
        return f"{fmt_time(m['time'], digits)} (조용하다가 시작)"
    return f"{fmt_time(m['time'], digits)} (+{m['rise_db']:.0f}dB)"


def _sound_section(data: dict) -> list[str]:
    rows = ["## 소리"]
    if not data["info"]["has_audio"]:
        return rows + ["- 소리 없음"]
    if not data.get("sound_heard", True):  # 아직 소리 단계 전이거나 소리를 읽지 못했다: "없음"이라고 쓰지 않는다
        return rows + [f"- {data['sounds_status']}"]
    loud = " · ".join(loud_label(m) for m in data["loud"])
    quiet = " · ".join(_range(q["start"], q["end"]) for q in data["quiet"])
    rows.append(f"- 큰 소리: {loud or '없음'}")
    rows.append(f"- 조용함: {quiet or '없음'}")
    if data["sounds"]:
        kinds = " · ".join(
            f"{_range(s['start'], s['end'])} {s['label']} ({s['prob']:.2f}{', 짐작' if s['guess'] else ''})"
            for s in data["sounds"])
    elif data["sounds_status"].startswith("듣지 못함"):
        kinds = data["sounds_status"]
    else:
        kinds = "없음"
    rows.append(f"- 종류: {kinds}")
    return rows


def _line(ln: dict) -> str:
    return f"- [{fmt_time(ln['start'])}] {ln['text']}"


def _speech_section(data: dict) -> list[str]:
    rows = ["## 대사"]
    lines = data["lines"]
    if not lines:
        status = data["speech_status"]
        return rows + ["- 없음" if status.startswith("whisper") else f"- {status}"]
    if len(lines) <= MAX_INLINE_LINES:
        return rows + [_line(ln) for ln in lines]
    for sc in data["scenes"]:
        first = next((ln for ln in lines if sc["start"] <= ln["start"] < sc["end"]), None)
        if first is not None:
            rows.append(_line(first))
    rows.append("- 전체 대사: transcript.md")
    return rows


def _image_section(data: dict) -> list[str]:
    rows = ["## 사진 목록"]
    rows += [f"- {im['file']} — {im['note']}" for im in data["images"]]
    return rows


def write_timeline(out: Path, data: dict) -> Path:
    info = data["info"]
    plan = data["plan"]
    compare = "키프레임만" if plan["keyframes_only"] else f"초당 {plan['sample_fps']:g}장"
    head = [
        f"# 영상 훑어보기: {Path(info['path']).name}",
        "",
        f"- 길이 {fmt_time(info['duration'])} · {info['width']}×{info['height']} · {info['fps']:.0f}fps"
        f" · {'소리 있음' if info['has_audio'] else '소리 없음'}",
        f"- 화면 비교: {compare} · 대사: {data['speech_status']} · 소리 종류: {data['sounds_status']}",
        f"- 결과 폴더: {out}",
    ]
    sections = [head, _scene_section(data), _motion_section(data), _small_section(data),
                _hint_section(data), _sound_section(data), _speech_section(data), _image_section(data)]
    text = "\n\n".join("\n".join(s) for s in sections) + "\n"
    path = Path(out) / "timeline.md"
    path.write_text(text, encoding="utf-8")
    return path


def write_transcript(out: Path, data: dict) -> Path | None:
    path = Path(out) / "transcript.md"
    if not data["lines"]:
        path.unlink(missing_ok=True)
        return None
    path.write_text("\n".join(_line(ln) for ln in data["lines"]) + "\n", encoding="utf-8")
    return path
