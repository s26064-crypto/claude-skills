import os
import subprocess
import sys

import pytest

from vwlib import speech
from vwlib.audio import load_audio
from vwlib.paths import cache_root
from vwlib.probe import probe
from vwlib.speech import choose_model, estimate_seconds, free_memory_gb, transcribe


def test_choose_model():
    assert choose_model(60, 8.0) == "small" and choose_model(60, 2.0) == "base"
    assert choose_model(60, 1.0) == "tiny" and choose_model(3600, 8.0) == "base"
    assert choose_model(60, None) == "small"


def test_estimate():
    assert estimate_seconds(600, "small") == 150 and estimate_seconds(600, "base") == 60


def test_free_memory():
    v = free_memory_gb()
    assert v is None or v > 0


# 실제 /proc/meminfo 모양. MemFree는 0.5GB뿐이지만 캐시를 비우면 쓸 수 있는 MemAvailable은 6GB.
MEMINFO = """\
MemTotal:       16303448 kB
MemFree:          524288 kB
MemAvailable:    6291456 kB
Buffers:          123456 kB
Cached:          5000000 kB
SwapCached:            0 kB
Active:          7000000 kB
Inactive:        4000000 kB
SwapTotal:       2097148 kB
SwapFree:        2097148 kB
"""

# 실제 macOS vm_stat 모양. 16KB 쪽 기준 free 1GB + speculative 0.5GB + inactive 2GB = 3.5GB.
VM_STAT = """\
Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                               65536.
Pages active:                            300000.
Pages inactive:                          131072.
Pages speculative:                        32768.
Pages throttled:                              0.
Pages wired down:                        150000.
Pages purgeable:                           5000.
"Translation faults":                 123456789.
Pages copy-on-write:                    1234567.
Pages zero filled:                     98765432.
Pages reactivated:                       123456.
Pages purged:                             12345.
File-backed pages:                       200000.
Anonymous pages:                         250000.
Pages stored in compressor:              100000.
Pages occupied by compressor:             30000.
Decompressions:                          500000.
Compressions:                            600000.
Pageins:                                 700000.
Pageouts:                                  1000.
Swapins:                                      0.
Swapouts:                                     0.
"""


def test_free_memory_on_linux_counts_reclaimable_cache(monkeypatch, tmp_path):
    meminfo = tmp_path / "meminfo"
    meminfo.write_text(MEMINFO)
    monkeypatch.setattr(speech, "MEMINFO", meminfo)
    monkeypatch.setattr(sys, "platform", "linux")
    assert free_memory_gb() == pytest.approx(6.0)


def test_free_memory_on_old_linux_without_mem_available(monkeypatch, tmp_path):
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("".join(l + "\n" for l in MEMINFO.splitlines() if not l.startswith("MemAvailable")))
    monkeypatch.setattr(speech, "MEMINFO", meminfo)
    monkeypatch.setattr(sys, "platform", "linux")
    pages = {"SC_AVPHYS_PAGES": 262144, "SC_PAGE_SIZE": 4096}
    monkeypatch.setattr(os, "sysconf", lambda name: pages[name], raising=False)
    assert free_memory_gb() == pytest.approx(1.0)


def test_free_memory_on_mac_reads_vm_stat(monkeypatch):
    def fake_run(args, **kwargs):
        assert args == ["vm_stat"]
        return subprocess.CompletedProcess(args, 0, stdout=VM_STAT, stderr="")

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(subprocess, "run", fake_run)
    assert free_memory_gb() == pytest.approx(3.5)


def test_free_memory_on_mac_without_vm_stat_is_unknown(monkeypatch):
    def missing(args, **kwargs):
        raise FileNotFoundError(args[0])

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(subprocess, "run", missing)
    assert free_memory_gb() is None


@pytest.mark.models
def test_transcribe_korean(tmp_path, synth, tts):
    wav = tts("안녕하세요 반갑습니다", tmp_path / "s.wav")
    if wav is None:
        pytest.skip("한국어 음성 합성 없음")
    a = load_audio(probe(synth(tmp_path / "v.mp4", duration=5, speech=[(1.0, wav)])))
    lines = transcribe(a, "base", cache_root())
    assert "안녕" in "".join(l.text for l in lines)
    assert 0.5 <= lines[0].start <= 1.8 and lines[0].words and all(w.start <= w.end for w in lines[0].words)
