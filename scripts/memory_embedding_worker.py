"""Offline inference subprocess. Optional dependencies live in the vault's ignored venv."""
import json
from pathlib import Path
import sys


def main():
    import numpy as np
    import onnxruntime as ort
    from tokenizers import Tokenizer

    model = Path(sys.argv[1])
    tokenizer = Tokenizer.from_file(str(model / "tokenizer.json"))
    tokenizer.enable_truncation(max_length=384)
    tokenizer.enable_padding(pad_id=1, pad_token="<pad>")
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    session = ort.InferenceSession(str(model / "model.onnx"), options, providers=["CPUExecutionProvider"])

    for line in sys.stdin:
        request = json.loads(line)
        encoded = tokenizer.encode_batch([request["kind"] + ": " + text for text in request["texts"]])
        inputs = {
            "input_ids": np.asarray([item.ids for item in encoded], dtype=np.int64),
            "attention_mask": np.asarray([item.attention_mask for item in encoded], dtype=np.int64),
        }
        if any(item.name == "token_type_ids" for item in session.get_inputs()):
            inputs["token_type_ids"] = np.asarray([item.type_ids for item in encoded], dtype=np.int64)
        hidden = session.run(None, inputs)[0]
        mask = inputs["attention_mask"][..., None]
        pooled = (hidden * mask).sum(axis=1) / mask.sum(axis=1)
        vectors = pooled / np.linalg.norm(pooled, axis=1, keepdims=True)
        print(json.dumps(vectors.tolist(), allow_nan=False, separators=(",", ":")), flush=True)


if __name__ == "__main__":
    main()
