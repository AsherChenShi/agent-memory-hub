"""Opt-in offline cross-encoder. Unavailable inference leaves retrieval scores intact."""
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


DEFAULT_MODEL_CANDIDATES = (
    Path("indexes/vectors/jina-reranker-v2-base-multilingual"),
    Path("indexes/vectors/bge-reranker-v2-m3"),
)
DEFAULT_VENV_PYTHON = Path("indexes/vectors/.venv/bin/python")


def _default_root():
    return Path(__file__).resolve().parent.parent


class LocalReranker:
    def __init__(self, model_path=None, *, root=None, python=None, scorer=None):
        base = Path(root).expanduser().resolve() if root is not None else _default_root()
        if model_path is not None:
            configured = model_path
        else:
            configured = os.environ.get("AGENT_MEMORY_RERANKER_MODEL")
        if configured is not None:
            if str(configured).strip().casefold() in {"", "0", "off", "none", "false"}:
                self.model = None
            else:
                self.model = Path(configured).expanduser().resolve()
        else:
            self.model = next((base / rel for rel in DEFAULT_MODEL_CANDIDATES if (base / rel / "model.onnx").is_file()), None)
        if python:
            self.python = str(python)
        elif os.environ.get("AGENT_MEMORY_RERANKER_PYTHON"):
            self.python = os.environ["AGENT_MEMORY_RERANKER_PYTHON"]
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
        self._retry_at = 0

    def available(self):
        from memory_inference_policy import client_only
        if client_only(self.root):
            return False
        return self.scorer is not None or bool(
            time.monotonic() >= self._retry_at and self.model and (self.model / "tokenizer.json").is_file()
            and ((self.model / "model.onnx").is_file()
                 or ((self.model / "config.json").is_file()
                     and any((self.model / name).is_file() for name in ("model.safetensors", "pytorch_model.bin")))))

    def close(self):
        if self._socket is not None:
            self._socket.close()
        if self._process is not None:
            self._process.kill()
            self._process.wait()
        self._process = self._socket = None
        self._buffer, self._ready = b"", False

    def _read(self, deadline):
        while b"\n" not in self._buffer:
            if not select.select([self._socket], [], [], max(0, deadline - time.monotonic()))[0]:
                raise TimeoutError
            data = self._socket.recv(16384)
            if not data:
                raise OSError("reranker worker disconnected")
            self._buffer += data
        line, self._buffer = self._buffer.split(b"\n", 1)
        return json.loads(line)

    def _start(self):
        env = {**os.environ, "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
               "HF_HUB_DISABLE_TELEMETRY": "1"}
        parent, child = socket.socketpair()
        try:
            with child:
                self._process = subprocess.Popen([self.python, "-I", str(Path(__file__).resolve()), str(self.model)],
                                                 stdin=child, stdout=child, stderr=subprocess.DEVNULL, env=env)
        except OSError:
            parent.close()
            raise
        self._socket = parent

    def _score_local(self, query, passages, deadline):
        if self._process is None:
            self._start()
        if not self._ready:
            try:
                self._ready = self._read(deadline) == "ready"
            except TimeoutError:
                return None  # Allow cold initialization to finish between requests.
            if not self._ready:
                raise ValueError("invalid reranker worker handshake")
        self._socket.settimeout(max(.001, deadline - time.monotonic()))
        self._socket.sendall(json.dumps([query, passages], ensure_ascii=False).encode() + b"\n")
        return self._read(deadline)

    def score_pairs(self, query, passages, *, timeout_ms=8000):
        if not passages or not self.available() or timeout_ms <= 0:
            return None
        passages = list(passages[:30])
        if not self._lock.acquire(blocking=False):
            return None
        try:
            if self.scorer is not None:
                if self._future is not None and not self._future.done():
                    return None
                pool = ThreadPoolExecutor(max_workers=1)
                self._future = pool.submit(self.scorer, query, passages)
                pool.shutdown(wait=False)
                scores = self._future.result(timeout=timeout_ms / 1000)
            else:
                scores = self._score_local(query, passages, time.monotonic() + timeout_ms / 1000)
            if (not isinstance(scores, (list, tuple)) or len(scores) != len(passages)
                    or not all(type(score) in (float, int) and isfinite(score) for score in scores)):
                return None
            return list(scores)
        except Exception:  # noqa: BLE001 - optional model and injected scorer fail back to RRF
            if self.scorer is None:
                self.close()
                self._retry_at = time.monotonic() + 10
            return None
        finally:
            self._lock.release()


@lru_cache(maxsize=1)
def runtime():
    scorer = LocalReranker()
    atexit.register(scorer.close)
    return scorer


def _onnx_model(path):
    import numpy as np
    import onnxruntime as ort
    from tokenizers import Tokenizer

    tokenizer = Tokenizer.from_file(str(path / "tokenizer.json"))
    tokenizer.enable_truncation(max_length=384)
    pad = tokenizer.token_to_id("[PAD]")
    if pad is None:
        pad = tokenizer.token_to_id("<pad>")
    if pad is None:
        raise ValueError("reranker tokenizer does not declare a padding token")
    tokenizer.enable_padding(pad_id=pad, pad_token=tokenizer.id_to_token(pad))
    options = ort.SessionOptions()
    options.intra_op_num_threads = 4
    runtime = ort.InferenceSession(str(path / "model.onnx"), options, providers=["CPUExecutionProvider"])
    names = [item.name for item in runtime.get_inputs()]
    output = next((item.name for item in runtime.get_outputs() if item.name == "logits"),
                  runtime.get_outputs()[0].name)
    fields = {"input_ids": "ids", "attention_mask": "attention_mask", "token_type_ids": "type_ids"}

    def predict(pairs):
        encoded_all = tokenizer.encode_batch(pairs)
        order = sorted(range(len(pairs)), key=lambda i: len(encoded_all[i].ids))
        results = [0.0] * len(pairs)
        for start in range(0, len(order), 8):
            idxs = order[start:start + 8]
            encoded = tokenizer.encode_batch([pairs[i] for i in idxs])
            values = runtime.run([output], {name: np.asarray([getattr(item, fields[name]) for item in encoded],
                                                              dtype=np.int64) for name in names if name in fields})[0]
            if values.ndim == 2 and values.shape[1] == 1:
                flat = values[:, 0].tolist()
            elif values.ndim == 1 and values.shape[0] == len(idxs):
                flat = values.tolist()
            else:
                raise ValueError(f"expected one ONNX relevance logit per pair, got {values.shape}")
            for orig_idx, score in zip(idxs, flat):
                results[orig_idx] = float(score)
        return results

    return predict


def _worker():
    path = Path(sys.argv[1])
    if (path / "model.onnx").is_file():
        predict = _onnx_model(path)
    else:
        from sentence_transformers import CrossEncoder

        model = CrossEncoder(str(path), local_files_only=True, trust_remote_code=False,
                             max_length=384, device="cpu")
        def predict(pairs):
            return model.predict(pairs, show_progress_bar=False).tolist()

    print(json.dumps("ready"), flush=True)
    for line in sys.stdin:
        query, passages = json.loads(line)
        print(json.dumps(predict([(query, passage) for passage in passages]), allow_nan=False), flush=True)


if __name__ == "__main__":
    _worker()
