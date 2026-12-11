"""Offline inference subprocess. Optional dependencies live in the vault's ignored venv."""
import json
import os
import sys
from pathlib import Path


def main():
    import numpy as np
    import onnxruntime as ort
    from tokenizers import Tokenizer

    model = Path(sys.argv[1])
    cfg_path = model / "config.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.is_file() else {}
    hidden_size = int(cfg.get("hidden_size", 384))
    pad_id = int(cfg.get("pad_token_id", 1))
    is_bge = "bge" in model.name.casefold() or hidden_size >= 1024
    max_len = 2048 if is_bge else 384
    use_e5_prefix = not is_bge

    tokenizer = Tokenizer.from_file(str(model / "tokenizer.json"))
    untruncated = None
    pad_token = tokenizer.id_to_token(pad_id) or "<pad>"
    tokenizer.enable_truncation(max_length=max_len)
    tokenizer.enable_padding(pad_id=pad_id, pad_token=pad_token)

    options = ort.SessionOptions()
    options.intra_op_num_threads = int(os.environ.get("AGENT_MEMORY_EMBED_THREADS", "6"))
    session = ort.InferenceSession(str(model / "model.onnx"), options, providers=["CPUExecutionProvider"])
    encoder_inputs = {item.name for item in session.get_inputs()}

    def infer(input_ids, masks, types):
        inputs = {
            "input_ids": np.asarray(input_ids, dtype=np.int64),
            "attention_mask": np.asarray(masks, dtype=np.int64),
        }
        if "token_type_ids" in encoder_inputs:
            inputs["token_type_ids"] = np.asarray(types, dtype=np.int64)
        out = session.run(None, inputs)[0]
        if out.ndim == 2:
            pooled = out.astype(np.float32)
        elif is_bge:
            pooled = out[:, 0, :].astype(np.float32)
        else:
            mask = inputs["attention_mask"][..., None].astype(np.float32)
            pooled = (out.astype(np.float32) * mask).sum(axis=1) / np.maximum(mask.sum(axis=1), 1e-9)
        norms = np.maximum(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-12)
        return pooled / norms

    def infer_windows(ids):
        width = max(map(len, ids))
        return infer(
            [row + [pad_id] * (width - len(row)) for row in ids],
            [[1] * len(row) + [0] * (width - len(row)) for row in ids],
            [[0] * width for _ in ids],
        )

    def span_vectors(pairs):
        nonlocal untruncated
        if not use_e5_prefix:
            texts = [prefix + "\n" + text if prefix else text for prefix, text in pairs]
            encoded_all = tokenizer.encode_batch(texts)
            order = sorted(range(len(texts)), key=lambda i: len(encoded_all[i].ids))
            result = np.zeros((len(texts), hidden_size), dtype=np.float32)
            for start in range(0, len(order), 16):
                idxs = order[start:start + 16]
                enc = tokenizer.encode_batch([texts[i] for i in idxs])
                vecs = infer([e.ids for e in enc], [e.attention_mask for e in enc], [e.type_ids for e in enc])
                for orig_idx, vec in zip(idxs, vecs):
                    result[orig_idx] = vec
            return result

        if untruncated is None:
            untruncated = Tokenizer.from_file(str(model / "tokenizer.json"))
        result, windows, owners = np.zeros((len(pairs), hidden_size), dtype=np.float32), [], []
        for index, (prefix, text) in enumerate(pairs):
            full = untruncated.encode("passage: " + prefix + "\n" + text).ids
            if len(full) <= 384:
                windows.append(full)
                owners.append(index)
                continue
            body = untruncated.encode(text, add_special_tokens=False).ids
            context = untruncated.encode("passage: " + prefix, add_special_tokens=False).ids
            wrapper = untruncated.encode("").ids
            budget = 384 - len(wrapper)
            prefix_length = min(70, max(3, budget - len(body)))
            context = context[:prefix_length]
            step = budget - len(context)
            for start in range(0, len(body), step):
                windows.append([wrapper[0], *context, *body[start:start + step], *wrapper[1:]])
                owners.append(index)
        order = sorted(range(len(windows)), key=lambda index: len(windows[index]))
        for start in range(0, len(order), 32):
            batch = order[start:start + 32]
            for index, vector in zip(batch, infer_windows([windows[index] for index in batch])):
                result[owners[index]] += vector
        norms = np.maximum(np.linalg.norm(result, axis=1, keepdims=True), 1e-12)
        return result / norms

    for line in sys.stdin:
        request = json.loads(line)
        if request["kind"] == "den_passage":
            vectors = span_vectors(request["texts"])
        else:
            texts = [request["kind"] + ": " + text for text in request["texts"]] if use_e5_prefix else request["texts"]
            encoded = tokenizer.encode_batch(texts)
            vectors = infer(
                [item.ids for item in encoded],
                [item.attention_mask for item in encoded],
                [item.type_ids for item in encoded],
            )
        print(json.dumps(vectors.tolist(), allow_nan=False, separators=(",", ":")), flush=True)


if __name__ == "__main__":
    main()
