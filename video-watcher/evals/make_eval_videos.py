"""평가용 합성 영상 두 개를 만든다 (flash-text-and-beep, fast-motion-direction).

실행: python make_eval_videos.py   (한국어 음성 Microsoft Heami Desktop 필요)
"""
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "tests"))

import synth  # noqa: E402


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        wav = synth.tts_wav("여기서 버튼을 누르세요", Path(tmp) / "line.wav")
        if wav is None:
            print("한국어 음성(Microsoft Heami Desktop)을 쓸 수 없어 영상을 만들 수 없습니다. "
                  "Windows 설정에서 한국어 음성을 설치한 뒤 다시 실행하세요.")
            return 1
        out1 = HERE / "flash-text-and-beep" / "files" / "clip.mp4"
        synth.make_video(
            out1, duration=12,
            scenes=[(0.0, (15, 20, 70)), (4.0, (235, 215, 90)), (8.0, (30, 140, 90))],
            flashes=[(5.2, 5.5, "BANANA")],
            beeps=[(8.0, 0.5, 1000)],
            speech=[(1.0, wav)])
    out2 = HERE / "fast-motion-direction" / "files" / "clip.mp4"
    synth.make_video(
        out2, duration=6, audio=False,
        box=[(2.0, 2.6, "ltr"), (2.6, 3.2, "rtl")])
    for p in (out1, out2):
        print(p, p.stat().st_size, "bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
