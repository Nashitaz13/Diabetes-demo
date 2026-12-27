"""Compare one live Champion call with the same trusted local model artifact."""
import argparse
import runpy
import json
from pathlib import Path

import joblib
import pandas as pd

from features import SAMPLE, transform, upstream
from platform_api import Platform


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("artifact", type=Path, help="Directory with model.joblib, calibration.json and label_mapping.json")
    args = parser.parse_args()
    folder = args.artifact
    repo = Path(upstream().__file__).resolve().parents[3]
    module_path = repo / "services/model-packager/src/mlops_calibration.py"
    calibration = runpy.run_path(str(module_path))
    features = transform(SAMPLE)
    model = joblib.load(folder / "model.joblib")
    frame = pd.DataFrame([features], columns=upstream().FEATURE_ORDER)
    metadata = json.loads((folder / "calibration.json").read_bytes())
    mapping = json.loads((folder / "label_mapping.json").read_bytes())
    if metadata.get("score_source") == "predict_proba_logit":
        score = calibration["positive_probability_logit"](float(model.predict_proba(frame)[0, 1]))
    else:
        score = float(model.decision_function(frame)[0])
    label, _, expected = calibration["calibrated_prediction"](score, metadata, mapping)
    got = Platform().predict(features)
    key = "positive_class_probability"
    delta = abs(expected[key] - got[key])
    print(json.dumps({"artifact_probability": expected[key], "api_probability": got[key],
                      "absolute_error": delta, "prediction": got["prediction_id"][:8],
                      "version": got["model_version_id"][:8], "label_matches": got["prediction"] == label}))
    if delta > 1e-8 or got["prediction"] != label:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
