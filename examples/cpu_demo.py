"""A small, deterministic CPU regression task. Run it through the research-run skill."""
import argparse
import json
import os
from pathlib import Path
import time


def publish(variable, data):
    target = Path(os.environ[variable])
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    tmp.replace(target)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--steps", type=int, default=12)
    parser.add_argument("--delay", type=float, default=1.0, help="Seconds per step")
    args = parser.parse_args()
    if args.steps < 1 or not 0 <= args.delay <= 60:
        parser.error("Use at least one step and a delay between 0 and 60 seconds.")
    if not all(os.environ.get(k) for k in ("RF_PROGRESS", "RF_METRICS")):
        parser.error("Launch via research-run so RF_PROGRESS and RF_METRICS are available.")

    # Fit y = 2x + 1. A short delay makes progress visible even on fast machines.
    points = [(x, 2*x + 1) for x in range(-2, 3)]
    weight = bias = 0.0
    for step in range(1, args.steps + 1):
        errors = [(x, weight*x + bias - y) for x, y in points]
        weight -= 0.2 * sum(x*err for x, err in errors) / len(errors)
        bias -= 0.2 * sum(err for _, err in errors) / len(errors)
        loss = sum((weight*x + bias - y)**2 for x, y in points) / len(points)
        publish("RF_METRICS", {"mse": loss, "weight": weight, "bias": bias})
        publish("RF_PROGRESS", {"done": step, "total": args.steps})
        print(f"Step {step}/{args.steps}  MSE {loss:.6f}", flush=True)
        if step < args.steps:
            time.sleep(args.delay)


if __name__ == "__main__":
    main()
