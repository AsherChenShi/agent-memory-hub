"""Offline smoke test for the installed NLI assets. Does not read a vault or tune thresholds."""
import argparse
import hashlib
import json
from pathlib import Path
import memory_nli

PAIRS = [
    ("The only office of this company is located in Paris.",
     "The only office of this company is located in Berlin."),
    ("这家公司的唯一总部位于北京。", "这家公司的唯一总部位于上海。"),
]
CONTROL = ("The project was cancelled in January.", "The project was cancelled in January.")


def check(nli):
    verdicts = nli.score_contradiction_pairs(PAIRS)
    control = nli.score_pairs([CONTROL])
    if not verdicts or len(verdicts) != len(PAIRS) or not control:
        return dict(passed=False, reason="model_or_scoring_unavailable")
    passed = all(v["contradiction"] >= .90 and v["min_contradiction"] >= .45
                 and v["entailment"] <= .12 for v in verdicts)
    return dict(passed=passed and control[0]["entailment"] >= .90,
                bidirectional_min=[v["min_contradiction"] for v in verdicts],
                identity_entailment=control[0]["entailment"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assets-root", type=Path, default=Path(__file__).resolve().parents[1])
    runtime = memory_nli.runtime(parser.parse_args().assets_root)
    report = check(runtime)
    if runtime.available():
        with (runtime.model/"model.onnx").open("rb") as file:
            digest = hashlib.sha256()
            for block in iter(lambda: file.read(1024*1024), b""):
                digest.update(block)
            report["model_sha256"] = digest.hexdigest()
    print(json.dumps(report, indent=2))
    raise SystemExit(int(not report["passed"]))
