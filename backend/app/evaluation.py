"""Reproducible measurement of the packaged detector fixtures, without AI/storage."""
import hashlib
import json
from pathlib import Path
import re
import tempfile
import platform
import statistics
from time import perf_counter

try:
    from .analyzer import analyze_project
    from .reference_rules import analyze_project as reference_project, VERSION as REFERENCE_VERSION
except ImportError:  # Standalone reproducibility command.
    from analyzer import analyze_project
    from reference_rules import analyze_project as reference_project, VERSION as REFERENCE_VERSION

BENCHMARK = Path(__file__).resolve().parents[1] / "benchmark"


class EvaluationError(Exception):
    pass


def metrics(tp, fp, fn, tn=None):
    return dict(tp=tp, fp=fp, fn=fn, tn=tn,
                precision=tp/(tp+fp) if tp+fp else None,
                recall=tp/(tp+fn) if tp+fn else None,
                f1=2*tp/(2*tp+fp+fn) if 2*tp+fp+fn else None)


def match_findings(expected, predicted):
    truth = {(item["issue_type"], item["line"]) for item in expected}
    guesses = {(item["issue_type"], item["line"]) for item in predicted}
    return metrics(len(truth & guesses), len(guesses-truth), len(truth-guesses))


def _measure(rows, rules, prediction_key):
    totals = dict(tp=0, fp=0, fn=0, tn=0)
    location = dict(tp=0, fp=0, fn=0)
    per_rule = {}
    errors = dict(false_positives=[], false_negatives=[])
    for rule in rules:
        classification = dict(tp=0, fp=0, fn=0, tn=0)
        exact = dict(tp=0, fp=0, fn=0)
        for row in rows:
            expected = [f for f in row["expected"] if f["issue_type"] == rule]
            predicted = [f for f in row[prediction_key] if f["issue_type"] == rule]
            key = ("tp" if predicted else "fn") if expected else ("fp" if predicted else "tn")
            classification[key] += 1
            matched = match_findings(expected, predicted)
            for key in exact:
                exact[key] += matched[key]
            truth = {(f["issue_type"], f["line"]) for f in expected}
            guesses = {(f["issue_type"], f["line"]) for f in predicted}
            for name, differences in [("false_positives", guesses-truth), ("false_negatives", truth-guesses)]:
                for _, line in sorted(differences):
                    errors[name].append(dict(case=row["case"], issue_type=rule, line=line,
                                             label_reason=row["rule_reasons"].get(rule, row["rationale"])))
        for key in totals:
            totals[key] += classification[key]
        for key in location:
            location[key] += exact[key]
        per_rule[rule] = dict(classification=metrics(**classification), exact_location=metrics(**exact))
    return dict(classification=metrics(**totals), exact_location=metrics(**location), per_rule=per_rule, errors=errors)


def run_benchmark(*, dataset="synthetic-v2", repeats=3):
    try:
        if dataset not in {"synthetic-v1", "synthetic-v2"} or type(repeats) is not int or not 1 <= repeats <= 20:
            raise ValueError("Choose a packaged dataset and 1-20 timing repetitions.")
        manifest_name = "labels-v1.json" if dataset == "synthetic-v1" else "labels.json"
        raw = (BENCHMARK / manifest_name).read_bytes()
        manifest = json.loads(raw)
        digest = hashlib.sha256(raw)
        rows = []
        times = {name: [0.0]*repeats for name in ["current", "reference"]}
        duplicates = {"current": 0, "reference": 0}
        for case in manifest["cases"]:
            name = case["id"]
            if not re.fullmatch(r"[a-z0-9_]+", name):
                raise ValueError("Invalid packaged case identifier.")
            source = (BENCHMARK / "cases" / (name + ".py.txt")).read_bytes()
            digest.update(name.encode()); digest.update(source)
            predictions = {}
            with tempfile.TemporaryDirectory(prefix="codepulse-benchmark-") as folder:
                (Path(folder) / (name + ".py")).write_bytes(source)
                systems = {"current": analyze_project, "reference": reference_project}
                for analyzer in systems.values():
                    analyzer(folder)  # One unmeasured warm-up per fixture/system.
                for repetition in range(repeats):
                    order = ["current", "reference"] if repetition % 2 == 0 else ["reference", "current"]
                    for system in order:
                        started = perf_counter()
                        result = systems[system](folder)
                        times[system][repetition] += perf_counter()-started
                        if result["summary"]["partial"] or result["summary"]["python_files_scanned"] != 1:
                            raise ValueError("A fixture could not be fully analyzed.")
                        predicted = result["findings"]
                        unique = {(f["issue_type"], f["line"]) for f in predicted}
                        if any(rule not in manifest["rules"] for rule, _ in unique):
                            raise ValueError("Benchmark rule scope must be updated for new detector rules.")
                        normalized = [dict(issue_type=rule,line=line) for rule,line in sorted(unique)]
                        if system in predictions and predictions[system] != normalized:
                            raise ValueError("Detector predictions changed between timing repetitions.")
                        predictions[system] = normalized
                        if repetition == 0:
                            duplicates[system] += len(predicted)-len(unique)
            expected = case["expected"]
            rows.append(dict(case=name, expected=expected, predicted=predictions["current"],
                             reference_predicted=predictions["reference"],
                             rationale=case.get("rationale", "Archived Stage 5 label; see synthetic-v2 rationale."),
                             rule_reasons=case.get("rule_reasons", {}),
                             exact_matches=match_findings(expected, predictions["current"])))
        current = _measure(rows, manifest["rules"], "predicted")
        reference = _measure(rows, manifest["rules"], "reference_predicted")
        timing = dict(repeats=repeats, warmups_per_fixture_system=1,
                      protocol="perf_counter seconds; temporary fixture setup and manifest loading excluded; each system includes source read, parse and rules; alternating measured order. Tiny-file microbenchmark, not throughput/general performance evidence.",
                      systems={name:dict(seconds=samples, mean_seconds=statistics.mean(samples), min_seconds=min(samples), max_seconds=max(samples)) for name,samples in times.items()})
        return dict(dataset_version=manifest["version"], dataset_sha256=digest.hexdigest(),
                    sample_size=len(rows), positive_fixtures=sum(bool(row["expected"]) for row in rows),
                    negative_fixtures=sum(not row["expected"] for row in rows),
                    rules=manifest["rules"], classification_units=len(rows)*len(manifest["rules"]),
                    classification=current["classification"], exact_location=current["exact_location"],
                    per_rule=current["per_rule"], errors=current["errors"],
                    duplicates_ignored=duplicates["current"], cases=rows,
                    comparison=dict(historical_baseline_available=False,
                                    reference_name=REFERENCE_VERSION,
                                    explanation="No versioned historical baseline is available. Reference is an independently implemented, file-wide Name/string-substring rule set, not a claimed historical release. Both systems use identical labels and fixtures.",
                                    systems=dict(current=dict(**current, duplicates_ignored=duplicates["current"]), reference=dict(**reference, duplicates_ignored=duplicates["reference"]))),
                    timing=timing,
                    environment=dict(python=platform.python_version(), platform=platform.system()),
                    detector_sha256=hashlib.sha256((Path(__file__).parent/"analyzer.py").read_bytes()).hexdigest(),
                    reference_sha256=hashlib.sha256((Path(__file__).parent/"reference_rules.py").read_bytes()).hexdigest(),
                    matching="Classification unit: fixture/rule pair. Each fixture/rule pair is counted once.",                    limitation="Measured only on curated synthetic fixtures, not a held-out real-world set. Borderline labels follow explicit policies; markers are not necessarily runtime defects. No training, automatic repair, calibrated risk or generalization claim.")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise EvaluationError("Included benchmark could not be evaluated.") from exc


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Measure packaged fixtures only; no AI or history writes.")
    parser.add_argument("--dataset", choices=["synthetic-v1", "synthetic-v2"], default="synthetic-v2")
    parser.add_argument("--repeats", type=int, default=3)
    arguments = parser.parse_args()
    print(json.dumps(run_benchmark(dataset=arguments.dataset, repeats=arguments.repeats), indent=2))
