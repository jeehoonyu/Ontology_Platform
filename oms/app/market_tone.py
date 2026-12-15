"""Inference for the three-class newsent TF-IDF export, without executable model files."""
import json
import math
import re
from collections import Counter
from functools import lru_cache


@lru_cache(maxsize=1)
def load(path, modified):
    return json.loads(path.read_text())


def predict(model, headline):
    tokens = re.findall(r"[a-z][a-z'\-]*[a-z]|[a-z]|\d+(?:\.\d+)?%?", headline.lower())
    grams = ["_".join(tokens[i:i+n]) for n in range(1, model["n"]+1) for i in range(len(tokens)-n+1)]
    counts = Counter(grams + ["tone|" + g for g in grams] + ["__target__tone"])
    vocab = model["vocab"]
    features = {vocab[k]: (1 + math.log(v)) * model["idf"][vocab[k]] for k, v in counts.items() if k in vocab}
    norm = math.hypot(*features.values()) or 1
    logits = [bias + sum(weights[i]*v for i, v in features.items()) / norm
              for bias, weights in zip(model["bias"], model["weights"], strict=True)]
    values = [math.exp(x - max(logits)) for x in logits]
    return [x / sum(values) for x in values]
