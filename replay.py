"""Send the patient-disjoint UCI replay partition through the public Champion API."""
import argparse
import json
import math
import os
import time

from app import create_app, now, score_features, submit_feedback
from platform_api import Platform, PlatformError
from replay_runner import prepare_replay_batch, run_replay_batch, simulated_outcome
from settings_store import load_settings


def log(**values):
    print(json.dumps({"utc": now(), **values}, ensure_ascii=False), flush=True)


def replay(app, client, args):
    batch, _ = prepare_replay_batch(args.csv, count=args.count, seed=args.seed, drill=args.drill)
    run_replay_batch(
        batch,
        score_fn=lambda c, features, label, arrives: score_features(app, c, features, label, arrives),
        client=client,
        delay=args.delay,
        workers=args.workers,
        align=args.align,
        align_offset=args.align_offset,
        on_receipt=lambda receipt: log(event="predict", **receipt),
    )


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
    app = create_app()
    settings = load_settings(app.config["DATABASE"])
    if args.command == "predict":
        csv_path = args.csv or settings.last_csv_path
        args.csv = csv_path
        if (
            not csv_path
            or not 1 <= args.count <= 20000
            or not math.isfinite(args.delay)
            or not 0 <= args.delay <= 86400
            or not 0 <= args.align <= 86400
            or not 0 <= args.align_offset < max(1, args.align)
        ):
            parser.error("Cần CSV công khai, số ca dương và độ trễ không âm.")
    try:
        client = Platform(settings)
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
