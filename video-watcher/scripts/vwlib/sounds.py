"""YAMNet(ONNX)으로 소리 종류를 알아낸다."""
from __future__ import annotations

import hashlib
import shutil
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .audio import SR

MODEL_URL = ("https://qaihub-public-assets.s3.us-west-2.amazonaws.com/qai-hub-models/models/"
             "yamnet/releases/v0.68.0/yamnet-onnx-float.zip")
MODEL_SHA256 = "c474976813fb7bd2ae433ba954c72804a2455fbbac91efdb73db9ea9a1cbc872"

PATCH_FRAMES = 96
PATCH_HOP_FRAMES = 48
FRAME_SEC = 0.01
SPEECH_IDX = range(0, 6)
SILENCE_IDX = 494
MIN_PROB = 0.2
GUESS_BELOW = 0.5
MERGE_GAP_SEC = 0.5
MEL_CHUNK_FRAMES = 4096


def _model_files(folder: Path) -> bool:
    return (folder / "labels.txt").is_file() and (folder / "yamnet_onnx" / "yamnet.onnx").is_file()


def _download(zip_path: Path) -> None:
    part = zip_path.with_name(zip_path.name + ".part")
    sha = hashlib.sha256()
    try:
        with urllib.request.urlopen(MODEL_URL, timeout=60) as resp, open(part, "wb") as f:
            while chunk := resp.read(1 << 20):
                sha.update(chunk)
                f.write(chunk)
        if sha.hexdigest() != MODEL_SHA256:
            raise RuntimeError("YAMNet 파일 확인 실패")
        part.replace(zip_path)
    except BaseException:
        part.unlink(missing_ok=True)
        raise


def yamnet_ready(cache: Path) -> bool:
    """YAMNet을 이미 받아 두었는지 (받지 않고 본다)."""
    return _model_files(Path(cache) / "yamnet" / "yamnet-onnx-float")


def ensure_yamnet(cache: Path) -> Path:
    """labels.txt와 yamnet_onnx/가 들어 있는 폴더를 돌려준다. 없거나 깨졌으면 다시 받는다."""
    root = Path(cache) / "yamnet"
    final = root / "yamnet-onnx-float"
    if yamnet_ready(cache):
        return final
    root.mkdir(parents=True, exist_ok=True)
    zip_path = root / "yamnet-onnx-float.zip"
    _download(zip_path)
    tmp = root / "yamnet-onnx-float.tmp"
    shutil.rmtree(tmp, ignore_errors=True)
    try:
        with zipfile.ZipFile(zip_path) as zf:
            zf.extractall(tmp)
        labels = next(tmp.rglob("labels.txt"), None)
        if labels is None or not _model_files(labels.parent):
            raise RuntimeError("YAMNet 파일 확인 실패")
        shutil.rmtree(final, ignore_errors=True)
        labels.parent.rename(final)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return final


def _hz2mel(f):
    return 1127.0 * np.log1p(f / 700.0)


def _mel_matrix(n_fft=512, n_mels=64, fmin=125.0, fmax=7500.0):
    nb = n_fft // 2 + 1
    mel = _hz2mel(np.linspace(0, SR / 2, nb)[1:])          # DC 칸 제외 (TF와 동일)
    edges = np.linspace(_hz2mel(fmin), _hz2mel(fmax), n_mels + 2)
    W = np.zeros((nb, n_mels), np.float32)
    for i in range(n_mels):
        lo, c, hi = edges[i:i + 3]
        W[1:, i] = np.maximum(0, np.minimum((mel - lo) / (c - lo), (hi - mel) / (hi - c)))
    return W


_MEL = _mel_matrix()
_WIN = 400
_HOP = 160
_WINDOW = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(_WIN) / _WIN)).astype(np.float32)  # 주기적 Hann


def log_mel(audio: np.ndarray) -> np.ndarray:
    """(프레임 수, 64) 로그 멜 스펙트로그램. YAMNet 원본 입력과 같다."""
    audio = np.asarray(audio, np.float32)
    n = 1 + max(0, len(audio) - _WIN) // _HOP
    if len(audio) < _WIN:
        audio = np.pad(audio, (0, _WIN - len(audio)))
    out = np.empty((n, 64), np.float32)
    for c0 in range(0, n, MEL_CHUNK_FRAMES):
        c1 = min(n, c0 + MEL_CHUNK_FRAMES)
        idx = np.arange(c0, c1)[:, None] * _HOP + np.arange(_WIN)[None, :]
        spec = np.abs(np.fft.rfft(audio[idx] * _WINDOW, n=512, axis=1)).astype(np.float32)
        out[c0:c1] = np.log(spec @ _MEL + 0.001)
    return out


@dataclass
class SoundSpan:
    start: float
    end: float
    label: str
    prob: float
    guess: bool


def classify_sounds(audio: np.ndarray, model_dir: Path) -> list[SoundSpan]:
    import onnxruntime as ort

    model_dir = Path(model_dir)
    labels = (model_dir / "labels.txt").read_text(encoding="utf-8").splitlines()
    sess = ort.InferenceSession(str(next((model_dir / "yamnet_onnx").glob("*.onnx"))),
                                providers=["CPUExecutionProvider"])
    in_name = sess.get_inputs()[0].name

    min_samples = _WIN + (PATCH_FRAMES - 1) * _HOP
    audio = np.asarray(audio, np.float32)
    duration = len(audio) / SR
    n_orig = 1 + max(0, len(audio) - _WIN) // _HOP
    padded = np.pad(audio, (0, max(0, min_samples - len(audio))))
    mel = log_mel(padded)
    patches = [(f0, mel[f0:f0 + PATCH_FRAMES]) for f0 in range(0, len(mel) - PATCH_FRAMES + 1, PATCH_HOP_FRAMES)]
    tail = patches[-1][0] + PATCH_HOP_FRAMES
    if tail < n_orig:  # 마지막 정규 패치가 끝까지 닿지 못했으면 끝부분만 따로 한 번 더
        seg = audio[tail * _HOP:]
        patches.append((tail, log_mel(np.pad(seg, (0, max(0, min_samples - len(seg)))))[:PATCH_FRAMES]))

    skip = list(SPEECH_IDX) + [SILENCE_IDX]
    spans: list[SoundSpan] = []
    last: dict[str, SoundSpan] = {}
    for f0, patch in patches:
        logits = sess.run(None, {in_name: patch[None, None, :, :]})[0].reshape(-1)
        probs = 1.0 / (1.0 + np.exp(-logits.astype(np.float64)))
        probs[skip] = 0.0
        k = int(np.argmax(probs))
        p = float(probs[k])
        if p < MIN_PROB:
            continue
        start = f0 * FRAME_SEC
        end = min(start + PATCH_FRAMES * FRAME_SEC, duration)
        label = labels[k].strip()
        prev = last.get(label)
        if prev is not None and start - prev.end <= MERGE_GAP_SEC:
            prev.end = end
            prev.prob = max(prev.prob, p)
            prev.guess = prev.prob < GUESS_BELOW
        else:
            span = SoundSpan(round(start, 2), end, label, p, p < GUESS_BELOW)
            spans.append(span)
            last[label] = span
    for s in spans:
        s.end = round(s.end, 2)
        s.prob = round(s.prob, 3)
    return spans
