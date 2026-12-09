"""실행 환경 준비: 처음 한 번 venv를 만들고 패키지를 설치한다. 표준 라이브러리만 쓴다.

사용: python setup_env.py [--dev]
마지막 줄에 VW_PYTHON=<python 경로>를 출력한다.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from vwlib import paths  # noqa: E402

REQUIREMENTS = HERE.parent / "requirements.txt"
CHECK = "import av, numpy, PIL, faster_whisper, onnxruntime"


def venv_python(venv: Path) -> Path:
    if sys.platform == "win32":
        return venv / "Scripts" / "python.exe"
    return venv / "bin" / "python"


def _imports_ok(py: Path) -> bool:
    if not py.exists():
        return False
    return subprocess.run([str(py), "-c", CHECK], capture_output=True).returncode == 0


def main(argv: list[str]) -> int:
    paths.utf8_stdio()
    dev = "--dev" in argv
    venv = paths.cache_root() / "venv"
    py = venv_python(venv)
    try:
        if not _imports_ok(py):
            if not py.exists():
                subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True)
            subprocess.run([str(py), "-m", "pip", "install", "-r", str(REQUIREMENTS)], check=True)
        if dev and subprocess.run([str(py), "-c", "import pytest"], capture_output=True).returncode != 0:
            subprocess.run([str(py), "-m", "pip", "install", "pytest"], check=True)
    except subprocess.CalledProcessError as e:
        what = "패키지를 설치하지 못했어요" if "pip" in e.cmd else "실행 환경(venv)을 만들지 못했어요"
        print(f"{what} (종료 코드 {e.returncode}). 네트워크 연결을 확인하고 다시 실행하세요.", file=sys.stderr)
        return 1
    except OSError as e:  # 폴더에 쓸 권한이 없거나 python을 찾지 못했다
        print(f"실행 환경(venv)을 만들지 못했어요 ({e.strerror or e}). {venv} 폴더에 쓸 수 있는지 확인하세요.",
              file=sys.stderr)
        return 1
    print(f"VW_PYTHON={py}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
