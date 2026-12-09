"""evals/의 시험 영상 두 개를 실제로 분석해서 사람이 정한 정답과 맞는지 본다.

CI가 Windows·Mac·Linux에서 이 파일을 돌려, 운영체제마다 설치·영상 읽기·모델이 제대로 도는지 확인한다.
정답은 각 case.yaml의 expected_outcome에 적힌 것이다.
"""
from pathlib import Path

import pytest

from vwlib.commands import run_overview
from vwlib.report import load_analysis

EVALS = Path(__file__).resolve().parent.parent / "evals"


@pytest.mark.models
def test_flash_text_and_beep_clip():
    # 장면 0·4·8초, 5.2~5.5초에 0.3초짜리 BANANA 글자, 8.0초 삐 소리, 1.0초 대사 "여기서 버튼을 누르세요"
    d = load_analysis(run_overview(EVALS / "flash-text-and-beep" / "files" / "clip.mp4", speech="now"))
    assert [s["start"] for s in d["scenes"]] == pytest.approx([0.0, 4.0, 8.0], abs=0.15)
    assert any(5.1 <= t <= 5.6 for t in d["small"])
    assert any(abs(m["time"] - 8.0) <= 0.15 for m in d["loud"])
    assert any("Beep" in s["label"] for s in d["sounds"])
    assert any("버튼" in line["text"] for line in d["lines"])


def test_fast_motion_clip():
    # 소리 없는 6초 영상. 2.0~3.2초에 상자가 오른쪽으로 갔다가 되돌아온다: 그 구간을 촘촘히 담은 모음판이 있어야 한다
    d = load_analysis(run_overview(EVALS / "fast-motion-direction" / "files" / "clip.mp4", speech="now"))
    assert len(d["scenes"]) == 1
    assert any(b["start"] <= 2.2 and b["end"] >= 3.0 and len(b["times"]) >= 6 for b in d["bursts"])
