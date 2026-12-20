"""Opt-in offline NLI cross-encoder (mDeBERTa-v3-mnli-xnli ONNX).

Unavailable local assets leave conflict detection and compilation unaffected.
"""
import atexit
import json
import os
import select
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from math import isfinite
from pathlib import Path
from threading import Lock

DEFAULT_MODEL_SUBPATH = Path("indexes/vectors/mdeberta-v3-base-mnli-xnli")
DEFAULT_VENV_PYTHON = Path("indexes/vectors/.venv/bin/python")
LABELS = ("entailment", "neutral", "contradiction")


def _default_root():
    return Path(__file__).resolve().parent.parent


class LocalNLI:
    def __init__(self, model_path=None, *, root=None, python=None, scorer=None):
        base = Path(root).expanduser().resolve() if root is not None else _default_root()
        configured = model_path if model_path is not None else os.environ.get("AGENT_MEMORY_NLI_MODEL")
        if configured:
            self.model = Path(configured).expanduser().resolve()
        else:
            candidate = base / DEFAULT_MODEL_SUBPATH
            self.model = candidate if candidate.is_dir() else None
        if python:
            self.python = str(python)
        elif os.environ.get("AGENT_MEMORY_NLI_PYTHON"):
            self.python = os.environ["AGENT_MEMORY_NLI_PYTHON"]
        else:
            venv_python = base / DEFAULT_VENV_PYTHON
            self.python = str(venv_python) if venv_python.is_file() else sys.executable
        self.root = base
        self.scorer = scorer
        self._lock = Lock()
        self._future = None
        self._process = self._socket = None
        self._ready = False
        self._buffer = b""
        self._retry_at = 0.0

    def available(self):
        from memory_inference_policy import client_only
        if client_only(self.root):
            return False
        return self.scorer is not None or bool(
            time.monotonic() >= self._retry_at
            and self.model
            and (self.model / "model.onnx").is_file()
            and (self.model / "tokenizer.json").is_file()
            and (self.model / "config.json").is_file()
        )

    def close(self):
        if self._socket is not None:
            self._socket.close()
        if self._process is not None:
            if self._process.poll() is None:
                self._process.kill()
            self._process.wait()
        self._process = self._socket = None
        self._buffer, self._ready = b"", False

    def _read(self, deadline):
        while b"\n" not in self._buffer:
            remaining = max(0.0, deadline - time.monotonic())
            if not select.select([self._socket], [], [], remaining)[0]:
                raise TimeoutError
            data = self._socket.recv(32768)
            if not data:
                raise OSError("NLI worker disconnected")
            self._buffer += data
        line, self._buffer = self._buffer.split(b"\n", 1)
        return json.loads(line)

    def _start(self):
        env = {
            **os.environ,
            "HF_HUB_OFFLINE": "1",
            "TRANSFORMERS_OFFLINE": "1",
            "HF_HUB_DISABLE_TELEMETRY": "1",
        }
        parent, child = socket.socketpair()
        try:
            with child:
                self._process = subprocess.Popen(
                    [self.python, "-I", str(Path(__file__).resolve()), str(self.model)],
                    stdin=child,
                    stdout=child,
                    stderr=subprocess.DEVNULL,
                    env=env,
                )
        except OSError:
            parent.close()
            raise
        self._socket = parent

    def _score_local(self, pairs, deadline):
        if self._process is None:
            self._start()
        if not self._ready:
            try:
                self._ready = self._read(deadline) == "ready"
            except TimeoutError:
                return None
            if not self._ready:
                raise ValueError("invalid NLI worker handshake")
        self._socket.settimeout(max(0.001, deadline - time.monotonic()))
        self._socket.sendall(json.dumps(pairs, ensure_ascii=False).encode() + b"\n")
        return self._read(deadline)

    def _validate(self, rows, expected):
        if not isinstance(rows, (list, tuple)) or len(rows) != expected:
            return None
        cleaned = []
        for row in rows:
            if not isinstance(row, dict):
                return None
            parsed = {}
            for label in LABELS:
                val = row.get(label)
                if type(val) not in (int, float) or not isfinite(val):
                    return None
                parsed[label] = float(val)
            cleaned.append(parsed)
        return cleaned

    def score_pairs(self, pairs, *, timeout_ms=15000):
        """Return [{entailment, neutral, contradiction}, ...] or None on fallback."""
        pairs = [(str(a), str(b)) for a, b in pairs]
        if not pairs or not self.available() or timeout_ms <= 0:
            return None
        if not self._lock.acquire(blocking=False):
            return None
        try:
            if self.scorer is not None:
                if self._future is not None and not self._future.done():
                    return None
                pool = ThreadPoolExecutor(max_workers=1)
                self._future = pool.submit(self.scorer, pairs)
                pool.shutdown(wait=False)
                raw = self._future.result(timeout=timeout_ms / 1000.0)
            else:
                raw = self._score_local(pairs, time.monotonic() + timeout_ms / 1000.0)
            return self._validate(raw, len(pairs))
        except Exception:  # noqa: BLE001 - optional offline model fails back cleanly
            if self.scorer is None:
                self.close()
                self._retry_at = time.monotonic() + 10.0
            return None
        finally:
            self._lock.release()

    def score_entailment(self, pairs, *, timeout_ms=15000):
        """Score P(premise entails hypothesis) for citation verification."""
        rows = self.score_pairs(pairs, timeout_ms=timeout_ms)
        if rows is None:
            return None
        return [row["entailment"] for row in rows]

    def score_contradiction_pairs(self, pairs, *, timeout_ms=20000, early_exit_threshold=0.35):
        """Run forward NLI first; only run reverse (B, A) when forward contradiction >= early_exit_threshold."""
        pairs = [(str(a), str(b)) for a, b in pairs]
        if not pairs:
            return []
        forward_rows = self.score_pairs(pairs, timeout_ms=timeout_ms)
        if forward_rows is None:
            return None
        reverse_idxs = [
            idx for idx, row in enumerate(forward_rows)
            if row["contradiction"] >= early_exit_threshold
        ]
        backward_map = {}
        if reverse_idxs:
            rev_rows = self.score_pairs([(pairs[i][1], pairs[i][0]) for i in reverse_idxs], timeout_ms=timeout_ms)
            if rev_rows is None:
                return None
            for idx, row in zip(reverse_idxs, rev_rows):
                backward_map[idx] = row
        merged = []
        for idx, ab in enumerate(forward_rows):
            ba = backward_map.get(idx)
            if ba is None:
                merged.append({
                    "contradiction": ab["contradiction"],
                    "mean_contradiction": 0.5 * ab["contradiction"],
                    "min_contradiction": 0.0,
                    "entailment": ab["entailment"],
                    "neutral": ab["neutral"],
                    "forward": ab,
                    "backward": None,
                })
            else:
                merged.append({
                    "contradiction": max(ab["contradiction"], ba["contradiction"]),
                    "mean_contradiction": 0.5 * (ab["contradiction"] + ba["contradiction"]),
                    "min_contradiction": min(ab["contradiction"], ba["contradiction"]),
                    "entailment": max(ab["entailment"], ba["entailment"]),
                    "neutral": min(ab["neutral"], ba["neutral"]),
                    "forward": ab,
                    "backward": ba,
                })
        return merged


@lru_cache(maxsize=4)
def runtime(root=None):
    key = str(Path(root).expanduser().resolve()) if root is not None else str(_default_root())
    model = LocalNLI(root=key)
    atexit.register(model.close)
    return model


def _label_indices(config_path):
    cfg = json.loads(config_path.read_text(encoding="utf-8"))
    raw = cfg.get("id2label") or {}
    mapping = {}
    for idx_str, name in raw.items():
        lower = str(name).strip().casefold()
        if lower in LABELS:
            mapping[lower] = int(idx_str)
    if set(mapping) != set(LABELS):
        raise ValueError(f"NLI config.json missing required labels: {raw}")
    return mapping


def _onnx_model(path):
    import numpy as np
    import onnxruntime as ort
    from tokenizers import Tokenizer

    mapping = _label_indices(path / "config.json")
    tokenizer = Tokenizer.from_file(str(path / "tokenizer.json"))
    tokenizer.enable_truncation(max_length=512)
    pad = tokenizer.token_to_id("[PAD]")
    if pad is None:
        pad = tokenizer.token_to_id("<pad>")
    if pad is None:
        pad = 0
    pad_token = tokenizer.id_to_token(pad) or "[PAD]"
    tokenizer.enable_padding(pad_id=pad, pad_token=pad_token)

    options = ort.SessionOptions()
    options.intra_op_num_threads = int(os.environ.get("AGENT_MEMORY_NLI_THREADS", "6"))
    provider_pref = os.environ.get("AGENT_MEMORY_NLI_PROVIDER", "cpu").strip().casefold()
    avail_providers = ort.get_available_providers()
    if provider_pref == "coreml" and "CoreMLExecutionProvider" in avail_providers:
        providers = ["CoreMLExecutionProvider", "CPUExecutionProvider"]
    else:
        providers = ["CPUExecutionProvider"]
    session = ort.InferenceSession(str(path / "model.onnx"), options, providers=providers)
    input_names = [item.name for item in session.get_inputs()]
    output_name = next((item.name for item in session.get_outputs() if item.name == "logits"),
                       session.get_outputs()[0].name)
    fields = {"input_ids": "ids", "attention_mask": "attention_mask", "token_type_ids": "type_ids"}

    def predict(pairs):
        encoded_all = tokenizer.encode_batch(pairs)
        order = sorted(range(len(pairs)), key=lambda i: len(encoded_all[i].ids))
        results = [None] * len(pairs)
        for start in range(0, len(order), 8):
            idxs = order[start:start + 8]
            batch = [pairs[i] for i in idxs]
            encoded = tokenizer.encode_batch(batch)
            feed = {
                name: np.asarray([getattr(item, fields[name]) for item in encoded], dtype=np.int64)
                for name in input_names
                if name in fields
            }
            logits = session.run([output_name], feed)[0]
            if logits.ndim != 2 or logits.shape[1] < 3:
                raise ValueError(f"unexpected NLI logits shape: {logits.shape}")
            shifted = logits - np.max(logits, axis=1, keepdims=True)
            exp = np.exp(shifted)
            probs = exp / np.sum(exp, axis=1, keepdims=True)
            for orig_idx, row in zip(idxs, probs):
                results[orig_idx] = {
                    label: float(row[mapping[label]])
                    for label in LABELS
                }
        return results

    return predict


def _worker():
    path = Path(sys.argv[1])
    predict = _onnx_model(path)
    print(json.dumps("ready"), flush=True)
    for line in sys.stdin:
        pairs = json.loads(line)
        print(json.dumps(predict([(a, b) for a, b in pairs]), allow_nan=False), flush=True)


if __name__ == "__main__":
    _worker()
