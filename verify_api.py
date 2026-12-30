"""Compare one live Champion call with the same trusted local model artifact."""
import argparse
import json
import math
import os
from pathlib import Path

import joblib
import pandas as pd

from features import SAMPLE, transform
from platform_api import Platform
from preprocessing import FEATURE_ORDER
from settings_store import load_settings

PROBABILITY_EPSILON = 1e-12


def _number(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def positive_probability_logit(probability):
    if not _number(probability) or not 0 <= probability <= 1:
        raise RuntimeError("predict_proba must return a finite probability between 0 and 1.")
    clipped = min(max(probability, PROBABILITY_EPSILON), 1 - PROBABILITY_EPSILON)
    return math.log(clipped) - math.log1p(-clipped)


def calibrated_prediction(score, calibration, mapping):
    if not _number(score):
        raise RuntimeError("The calibrated model must return one finite raw score.")
    if "temperature" in calibration:
        logit = score / calibration["temperature"]
    else:
        logit = calibration["slope"] * score + calibration["intercept"]
    if math.isnan(logit):
        raise RuntimeError("Calibrated logit is undefined.")
    if logit >= 0:
        probability = 1 / (1 + math.exp(-logit))
    else:
        exp_logit = math.exp(logit)
        probability = exp_logit / (1 + exp_logit)
    threshold = calibration["decision_threshold"]
    positive = probability >= threshold
    confidence = round(100 * (probability if positive else 1 - probability), 2)
    metadata = {
        "positive_class_probability": probability,
        "decision_threshold": threshold,
        "calibration_version": calibration["calibration_version"],
        "class_mapping": mapping,
    }
    return mapping["1" if positive else "0"], confidence, metadata


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("artifact", type=Path, help="Directory with model.joblib, calibration.json and label_mapping.json")
    args = parser.parse_args()
    folder = args.artifact
    features = transform(SAMPLE)
    model = joblib.load(folder / "model.joblib")
    frame = pd.DataFrame([features], columns=FEATURE_ORDER)
    metadata = json.loads((folder / "calibration.json").read_bytes())
    mapping = json.loads((folder / "label_mapping.json").read_bytes())
    if metadata.get("score_source") == "predict_proba_logit":
        score = positive_probability_logit(float(model.predict_proba(frame)[0, 1]))
    else:
        score = float(model.decision_function(frame)[0])
    label, _, expected = calibrated_prediction(score, metadata, mapping)
    db_path = Path(os.getenv("DEMO_DB") or Path(__file__).with_name("demo.sqlite3"))
    got = Platform(load_settings(db_path)).predict(features)
    key = "positive_class_probability"
    delta = abs(expected[key] - got[key])
    print(json.dumps({"artifact_probability": expected[key], "api_probability": got[key],
                      "absolute_error": delta, "prediction": got["prediction_id"][:8],
                      "version": got["model_version_id"][:8], "label_matches": got["prediction"] == label}))
    if delta > 1e-8 or got["prediction"] != label:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
