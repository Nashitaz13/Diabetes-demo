"""Send the patient-disjoint UCI replay partition through the public Champion API."""
import argparse
import json
import math
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pandas as pd

from app import create_app, now, score_features, submit_feedback
from features import InvalidRecord, transform, upstream
from platform_api import Platform, PlatformError


def log(**values):
    print(json.dumps({"utc": now(), **values}, ensure_ascii=False), flush=True)


def simulated_outcome(features, observed):
    if features["had_inpatient_days"] == 0 and features["num_medications"] >= 16:
        return 1
    return observed


def replay(app, client, args):
    dataset = pd.read_csv(args.csv, keep_default_na=False)
    prepared = upstream().preprocess_uci_diabetes_data(dataset)
    eligible = upstream().calibration_partitions(prepared, args.seed)["replay"]
    eligible = eligible.sample(frac=1, random_state=args.seed)
    batch = []
    for index in eligible.index:
        try:
            features = transform(dataset.loc[index].to_dict())
        except InvalidRecord:
            continue  # The manual form and replay reject the same out-of-domain rows.
        label = int(eligible.loc[index, "readmit_30_days"])
        batch.append((features, simulated_outcome(features, label) if args.drill else label))
        if len(batch) == args.count:
            break
    if len(batch) != args.count:
        raise PlatformError("Tập Replay không có đủ hồ sơ hợp lệ.")
    if args.align:
        time.sleep((args.align_offset - time.time()) % args.align + 3)
    if not client.key and os.getenv("MLOPS_OWNER_EMAIL") and os.getenv("MLOPS_OWNER_PASSWORD"):
        client.owner_headers()

    def send(case):
        features, label = case
        arrives = (datetime.now(timezone.utc) + timedelta(seconds=args.delay)).isoformat(timespec="seconds")
        result = score_features(app, client, features, label, arrives)
        return {"prediction": result["prediction_id"][:8], "version": result["model_version_id"][:8],
                "outcome_available_at": arrives, "utc": now()}

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for receipt in pool.map(send, batch):
            log(event="predict", **receipt)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    score = commands.add_parser("predict")
    score.add_argument("--csv", default=os.getenv("DIABETES_CSV"))
    score.add_argument("--count", type=int, required=True)
    score.add_argument("--delay", type=float, default=60)
    score.add_argument("--drill", action="store_true", help="Use the planned simulated concept drift")
    score.add_argument("--seed", type=int, default=445)
    score.add_argument("--workers", type=int, choices=range(1, 9), default=4)
    score.add_argument("--align-offset", type=int, default=0, help="Offset within UTC alignment in seconds")
    score.add_argument("--align", type=int, default=0, help="Align to a UTC CT window duration in seconds")
    feedback = commands.add_parser("feedback")
    feedback.add_argument("--watch", type=int, default=0, help="Seconds to poll CT and release mature outcomes")
    commands.add_parser("status")
    args = parser.parse_args()
    if args.command == "predict" and (not args.csv or not 1 <= args.count <= 20000 or not math.isfinite(args.delay) or not 0 <= args.delay <= 86400 or not 0 <= args.align <= 86400 or not 0 <= args.align_offset < max(1, args.align)):
        parser.error("Cần CSV công khai, số ca dương và độ trễ không âm.")
    try:
        client, app = Platform(), create_app()
        if args.command == "predict":
            replay(app, client, args)
        elif args.command == "status":
            state = client.status()
            if state["champion"]:
                state["champion"] = state["champion"][:8]
            log(event="ct", **state)
        else:
            deadline = time.monotonic() + args.watch
            last = None
            while True:
                report = submit_feedback(app, client, now())
                if report != last or report["accepted"]:
                    log(event="feedback", **report)
                last = report
                if time.monotonic() >= deadline:
                    break
                time.sleep(5)
    except PlatformError as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
