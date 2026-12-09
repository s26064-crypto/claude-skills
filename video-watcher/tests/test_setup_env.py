import subprocess

import setup_env


def test_pip_failure_is_one_korean_line(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(setup_env.paths, "cache_root", lambda: tmp_path)  # 진짜 venv는 건드리지 않는다

    def fake_run(cmd, *a, **k):
        if "pip" in cmd:
            raise subprocess.CalledProcessError(1, cmd)
        return subprocess.CompletedProcess(cmd, 0)  # venv 만들기는 된 셈 친다
    monkeypatch.setattr(setup_env.subprocess, "run", fake_run)
    assert setup_env.main([]) == 1
    out = capsys.readouterr()
    err = out.err.strip().splitlines()
    assert len(err) == 1 and "설치하지 못했어요" in err[0] and "네트워크" in err[0]
    assert "VW_PYTHON=" not in out.out


def test_os_error_is_one_korean_line(tmp_path, monkeypatch, capsys):
    # 폴더에 쓸 권한이 없거나 python을 찾지 못하면 subprocess가 OSError를 낸다: 긴 traceback 대신 한 줄
    monkeypatch.setattr(setup_env.paths, "cache_root", lambda: tmp_path)

    def denied(cmd, *a, **k):
        raise PermissionError(13, "Access is denied", str(cmd[0]))
    monkeypatch.setattr(setup_env.subprocess, "run", denied)
    assert setup_env.main([]) == 1
    out = capsys.readouterr()
    err = out.err.strip().splitlines()
    assert len(err) == 1 and "실행 환경(venv)을 만들지 못했어요" in err[0]
    assert "VW_PYTHON=" not in out.out
