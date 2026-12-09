"""video-watcher 명령줄: info / overview / listen / zoom."""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from vwlib.paths import utf8_stdio  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="watch.py", description="영상을 훑어보고 timeline.md를 만든다")
    sub = ap.add_subparsers(dest="cmd", required=True)
    nf = sub.add_parser("info", help="길이·해상도와 overview 예상 시간만 보기")
    nf.add_argument("video", type=Path)
    nf.add_argument("--speech", choices=["auto", "now", "skip"], default="auto")
    ov = sub.add_parser("overview", help="영상 훑어보기")
    ov.add_argument("video", type=Path)
    ov.add_argument("--speech", choices=["auto", "now", "skip"], default="auto")
    ov.add_argument("--budget", type=int)
    ov.add_argument("--out", type=Path)
    ls = sub.add_parser("listen", help="대사 받아 적기")
    ls.add_argument("video", type=Path)
    ls.add_argument("--model", choices=["tiny", "base", "small"])
    zm = sub.add_parser("zoom", help="한 구간을 촘촘히 보기")
    zm.add_argument("video", type=Path)
    zm.add_argument("start", type=float)
    zm.add_argument("end", type=float)
    zm.add_argument("--fps", type=float, default=30.0)
    return ap


def main(argv: list[str] | None = None) -> int:
    utf8_stdio()
    args = build_parser().parse_args(argv)
    from vwlib import commands
    from vwlib.probe import VideoError

    try:
        if args.cmd == "info":
            commands.run_info(args.video, args.speech)
        elif args.cmd == "overview":
            commands.run_overview(args.video, args.out, args.speech, args.budget)
        elif args.cmd == "listen":
            commands.run_listen(args.video, args.model)
        else:
            commands.run_zoom(args.video, args.start, args.end, args.fps)
    except VideoError as e:
        print(e, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
