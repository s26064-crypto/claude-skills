import os
import tempfile
from pathlib import Path

import pytest

from vwlib.paths import out_dir_for
from vwlib.probe import VideoError, probe


def test_probe_basic(tmp_path, synth):
    info = probe(synth(tmp_path / "a.mp4", duration=3.0))
    assert abs(info.duration - 3.0) < 0.05 and abs(info.fps - 30) < 0.5
    assert (info.width, info.height, info.has_audio) == (640, 360, True)


def test_probe_no_audio(tmp_path, synth):
    assert probe(synth(tmp_path / "a.mp4", duration=2.0, audio=False)).has_audio is False


def test_probe_audio_only_raises(tmp_path, synth):
    with pytest.raises(VideoError, match="영상 트랙이 없"):
        probe(synth(tmp_path / "a.m4a", duration=2.0, video=False))


def test_probe_garbage_raises(tmp_path):
    p = tmp_path / "x.mp4"; p.write_bytes(b"not a video")
    with pytest.raises(VideoError, match="열 수 없"):
        probe(p)


def test_out_dir_env_override(tmp_path, synth, monkeypatch):
    v = synth(tmp_path / "v.mp4", duration=1.0, audio=False)
    monkeypatch.setenv("VW_OUT_ROOT", str(tmp_path / "outs"))
    assert out_dir_for(v).parent == tmp_path / "outs"
    monkeypatch.delenv("VW_OUT_ROOT")
    assert out_dir_for(v).parent == Path(tempfile.gettempdir()) / "video-watcher"


def test_out_dir_korean_name(tmp_path, synth):
    v = synth(tmp_path / "타임라인 1 (3).mp4", duration=1.0)
    d = out_dir_for(v)
    assert d.name.startswith("타임라인_1__3_-") and d.parent.name == "video-watcher"
    assert out_dir_for(v) == d
    os.utime(v, ns=(1, 1)); assert out_dir_for(v) != d


def test_probe_duration_less_webm(tmp_path):
    from synth import make_live_webm
    v = make_live_webm(tmp_path / "live.webm", duration=3, scenes=[(0, (200, 0, 0)), (1.5, (0, 200, 0))])
    info = probe(v)
    assert abs(info.duration - 3.0) <= 0.1 and abs(info.fps - 30) < 0.5


def test_probe_unknown_duration_raises(tmp_path):
    from synth import make_live_webm
    v = make_live_webm(tmp_path / "empty.webm", duration=1)
    data = v.read_bytes()
    v.write_bytes(data[:data.index(b"\x1f\x43\xb6\x75") + 4])  # 첫 Cluster 머리에서 자른다: 영상 트랙만 있고 프레임이 없다
    with pytest.raises(VideoError, match="영상 길이를 알 수 없어요"):
        probe(v)


@pytest.mark.parametrize("rotate, size", [(90, (180, 320)), (-90, (180, 320)), (180, (320, 180)), (0, (320, 180))])
def test_probe_reports_display_size_after_rotation(tmp_path, synth, rotate, size):
    from vwlib.render import grab_frames
    info = probe(synth(tmp_path / "r.mp4", duration=1, size=(320, 180), audio=False, rotate=rotate))
    assert (info.width, info.height) == size
    (_, img), = grab_frames(info, [0.5])
    assert img.size == size  # 사진도 같은 방향으로 나온다
