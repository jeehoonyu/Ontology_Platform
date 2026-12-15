"""Train a research-only sentence tone model and verify the exported classifier."""
import hashlib
import io
import json
import os
import re
import zipfile
from pathlib import Path

import httpx
import numpy as np
import pandas as pd
from sklearn.metrics import classification_report, confusion_matrix
from sklearn.model_selection import StratifiedGroupKFold
from newsent.model import TargetSentimentModel
from app.market_tone import predict

URL = "https://huggingface.co/datasets/takala/financial_phrasebank/resolve/8d3fe0c36d5feec6b3cc5e455b0fcb4820fb9964/data/FinancialPhraseBank-v1.0.zip"
DIGEST = "0e1a06c4900fdae46091d031068601e3773ba067c7cecb5b0da1dcba5ce989a6"


def main():
    path = Path(os.environ["NEWSENT_TONE_MODEL"])
    raw = httpx.get(URL, follow_redirects=True, timeout=30).raise_for_status().content
    if hashlib.sha256(raw).hexdigest() != DIGEST:
        raise ValueError("Unexpected corpus digest")
    lines = zipfile.ZipFile(io.BytesIO(raw)).read("FinancialPhraseBank-v1.0/Sentences_50Agree.txt")
    frame = pd.DataFrame([line.rsplit("@", 1) for line in lines.decode("latin1").splitlines()],
                         columns=["headline", "label"])
    frame["target"] = "tone"
    frame["label"] = frame.label.map({"negative": -1, "neutral": 0, "positive": 1})
    groups = frame.headline.map(lambda s: " ".join(re.findall("[a-z]+", s.lower())))
    train, test = next(StratifiedGroupKFold(5, shuffle=True, random_state=42).split(frame, frame.label, groups))
    assert not set(groups.iloc[train]).intersection(groups.iloc[test])
    model = TargetSentimentModel().fit(frame.iloc[train])
    held = frame.iloc[test]
    vec, clf = model.pipeline.named_steps.values()
    assert list(clf.classes_) == [-1, 0, 1]
    artifact = dict(vocab=vec.vocabulary_, idf=vec.idf_.tolist(), weights=clf.coef_.tolist(),
                    bias=clf.intercept_.tolist(), n=model.ngram_max, digest=DIGEST)
    data = json.dumps(artifact, default=int, sort_keys=True)
    artifact = json.loads(data)
    probabilities = np.array([predict(artifact, s) for s in held.headline])
    np.testing.assert_allclose(probabilities, model.predict_proba(held.target, held.headline), atol=1e-8)
    pred = probabilities.argmax(axis=1)-1
    report = dict(source=URL, digest=DIGEST, train=len(train), test=len(test),
                  majority_accuracy=float((held.label == frame.iloc[train].label.mode()[0]).mean()),
                  confusion=confusion_matrix(held.label, pred).tolist(),
                  scores=classification_report(held.label, pred, target_names=["negative","neutral","positive"], output_dict=True))
    if os.getenv("FINBERT_DIR"):
        from app.finbert import classify
        other = np.argmax(classify(held.headline.tolist()), axis=1) - 1
        report["finbert"] = dict(
            revision="Xenova/finbert@8f269abebfdd9009d7d9b5e96af7e5c6bfe50b20",
            warning="Possible PhraseBank training overlap for FinBERT. Descriptive comparison only.",
            agreement=float((other == pred).mean()),
            confusion=confusion_matrix(held.label, other).tolist(),
            scores=classification_report(held.label, other, target_names=["negative", "neutral", "positive"], output_dict=True))
    print(json.dumps(report, indent=2))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data)
    path.with_suffix(".metrics.json").write_text(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
