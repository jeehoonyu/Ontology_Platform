"""Optional local CPU inference. Output order matches market_tone."""
import json
import os
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=1)
def load(folder):
    import onnxruntime as ort
    from tokenizers import Tokenizer
    root = Path(folder)
    tokenizer = Tokenizer.from_file(str(root / "tokenizer.json"))
    tokenizer.enable_padding()
    tokenizer.enable_truncation(max_length=128)
    options = ort.SessionOptions()
    options.intra_op_num_threads = 4
    session = ort.InferenceSession(str(root / "model_quantized.onnx"), options,
                                   providers=["CPUExecutionProvider"])
    labels = json.loads((root / "config.json").read_text())["label2id"]
    return tokenizer, session, [labels[k] for k in ("negative", "neutral", "positive")]


def classify(texts):
    import numpy as np
    tokenizer, session, order = load(os.environ["FINBERT_DIR"])
    fields = dict(input_ids="ids", attention_mask="attention_mask", token_type_ids="type_ids")
    rows = []
    for i in range(0, len(texts), 16):
        batch = tokenizer.encode_batch(texts[i:i+16])
        inputs = {p.name: np.array([getattr(e, fields[p.name]) for e in batch], dtype=np.int64)
                  for p in session.get_inputs()}
        logits = session.run(None, inputs)[0][:, order]
        exp = np.exp(logits - logits.max(axis=1, keepdims=True))
        rows.extend((exp / exp.sum(axis=1, keepdims=True)).tolist())
    return rows
