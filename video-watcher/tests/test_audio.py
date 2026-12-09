import hashlib
import tracemalloc
import zipfile

import numpy as np
import pytest

from vwlib.audio import load_audio, loudness
from vwlib.paths import cache_root
from vwlib.probe import probe
from vwlib import sounds
from vwlib.sounds import classify_sounds, ensure_yamnet, log_mel


def _audio(tmp_path, synth, **kw):
    return load_audio(probe(synth(tmp_path / "v.mp4", **kw)))


def test_load_audio_none(tmp_path, synth):
    assert _audio(tmp_path, synth, duration=2, audio=False) is None


def test_load_audio_shape(tmp_path, synth):
    a = _audio(tmp_path, synth, duration=3)
    assert a.dtype == np.float32 and a.ndim == 1 and abs(len(a) - 48000) <= 800


def test_loud_moment_and_quiet(tmp_path, synth):
    m, q = loudness(_audio(tmp_path, synth, duration=4, beeps=[(2.5, 0.5, 1000)]))
    assert len(m) == 1 and abs(m[0].time - 2.5) <= 0.15
    assert q and q[0].start == 0.0 and 2.3 <= q[0].end <= 2.6


def test_log_mel_shape():
    assert log_mel(np.zeros(16000, np.float32)).shape == (98, 64)


@pytest.mark.models
def test_yamnet_beep(tmp_path, synth):
    a = _audio(tmp_path, synth, duration=5, beeps=[(2.0, 1.0, 1000)])
    s = classify_sounds(a, ensure_yamnet(cache_root()))
    assert any(x.label == "Beep, bleep" and x.start < 3.0 and x.end > 2.0 and not x.guess for x in s)


@pytest.mark.models
def test_yamnet_silence_not_listed(tmp_path, synth):
    assert classify_sounds(_audio(tmp_path, synth, duration=3), ensure_yamnet(cache_root())) == []


def _sine(sec, hz=1000, amp=0.5):
    return (amp * np.sin(2 * np.pi * hz * np.arange(int(sec * 16000)) / 16000)).astype(np.float32)


def _burst_audio(second_gap):
    a = np.zeros(int(16000 * (1.5 + 0.15 + second_gap + 0.15 + 1.0)), np.float32)
    for start in (1.5, 1.5 + second_gap + 0.15):
        i = int(start * 16000)
        a[i:i + 2400] = _sine(0.15)
    return a


def test_loud_chain_merge():
    m, _ = loudness(_burst_audio(0.25))
    assert len(m) == 1 and abs(m[0].time - 1.5) <= 0.15
    m, _ = loudness(_burst_audio(1.0))
    assert len(m) == 2


def _peak_ratio(fn, nbytes: int) -> float:
    """fn을 돌리는 동안 numpy가 새로 잡은 메모리의 최고치 ÷ nbytes."""
    tracemalloc.start()
    try:
        base = tracemalloc.get_traced_memory()[0]
        tracemalloc.reset_peak()
        fn()
        return (tracemalloc.get_traced_memory()[1] - base) / nbytes
    finally:
        tracemalloc.stop()


def test_loudness_memory_stays_small():
    a = np.random.default_rng(0).normal(0, 0.1, 60 * 16000).astype(np.float32)
    assert _peak_ratio(lambda: loudness(a), a.nbytes) <= 1.5  # 긴 영상의 소리도 소리 크기만큼만 더 쓴다


def test_load_audio_memory_has_no_extra_copy(tmp_path, synth):
    info = probe(synth(tmp_path / "v.mp4", duration=60, fps=5, size=(160, 90), start_offset=0.5))
    n = 60 * 16000 * 4
    assert _peak_ratio(lambda: load_audio(info), n) <= 2.3  # 조각들 + 이어 붙인 한 벌 (그 밖의 복사 없음)


def test_log_mel_chunked_equals_unchunked(monkeypatch):
    noise = np.random.default_rng(0).normal(0, 0.1, 160000).astype(np.float32)
    whole = log_mel(noise)
    monkeypatch.setattr(sounds, "MEL_CHUNK_FRAMES", 100)
    assert np.allclose(log_mel(noise), whole, atol=1e-5)


def _fake_zip(tmp_path, monkeypatch, *, with_onnx=True, good_hash=True):
    z = tmp_path / "src.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("yamnet-onnx-float/labels.txt", "Speech\n")
        if with_onnx:
            zf.writestr("yamnet-onnx-float/yamnet_onnx/yamnet.onnx", "x")
    monkeypatch.setattr(sounds, "MODEL_URL", z.as_uri())
    digest = hashlib.sha256(z.read_bytes()).hexdigest() if good_hash else "0" * 64
    monkeypatch.setattr(sounds, "MODEL_SHA256", digest)


def test_ensure_yamnet_repairs_broken_cache(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    broken = cache / "yamnet" / "yamnet-onnx-float"
    broken.mkdir(parents=True)
    (broken / "labels.txt").write_text("Speech\n")
    _fake_zip(tmp_path, monkeypatch)
    folder = ensure_yamnet(cache)
    assert (folder / "labels.txt").is_file() and (folder / "yamnet_onnx" / "yamnet.onnx").is_file()


def test_ensure_yamnet_hash_mismatch(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    _fake_zip(tmp_path, monkeypatch, good_hash=False)
    with pytest.raises(RuntimeError, match="YAMNet 파일 확인 실패"):
        ensure_yamnet(cache)
    assert not list((cache / "yamnet").glob("*.part")) and not list((cache / "yamnet").glob("*.zip"))


def test_ensure_yamnet_incomplete_zip(tmp_path, monkeypatch):
    _fake_zip(tmp_path, monkeypatch, with_onnx=False)
    with pytest.raises(RuntimeError, match="YAMNet 파일 확인 실패"):
        ensure_yamnet(tmp_path / "cache")
    assert not (tmp_path / "cache" / "yamnet" / "yamnet-onnx-float").exists()


@pytest.mark.models
def test_yamnet_short_audio():
    s = classify_sounds(_sine(0.5), ensure_yamnet(cache_root()))
    assert any(x.label == "Beep, bleep" for x in s)


@pytest.mark.models
def test_yamnet_tail_patch():
    a = np.zeros(int(2.3 * 16000), np.float32)
    a[-int(0.3 * 16000):] = _sine(0.3)
    s = classify_sounds(a, ensure_yamnet(cache_root()))
    assert any(x.label == "Beep, bleep" and abs(x.end - 2.3) <= 0.05 for x in s)


def test_loud_after_quiet_is_marked(tmp_path, synth):
    # 완전히 조용하다가 나는 소리는 "커진 폭"이 바닥(−90dB)부터 재져 의미 없이 크다 → 따로 표시한다
    m, _ = loudness(_audio(tmp_path, synth, duration=4, beeps=[(2.5, 0.5, 1000)]))
    assert len(m) == 1 and m[0].after_quiet


def test_loud_over_background_is_not_after_quiet():
    a = _sine(4.0, hz=300, amp=0.03)        # 계속 깔린 소리(약 −33dB)
    i = int(1.5 * 16000)
    a[i:i + 2400] += _sine(0.15, amp=0.5)   # 그 위에 갑자기 큰 소리
    m, _ = loudness(a)
    assert len(m) == 1 and abs(m[0].time - 1.5) <= 0.15 and not m[0].after_quiet
