"""Validate ONLY packaged, authored projects. Never execute fixture programs."""
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import platform
import tempfile
from time import perf_counter
from unittest.mock import patch

try:
    from . import analyzer
except ImportError:
    import analyzer

FIXTURES = Path(__file__).resolve().parents[1] / "project_validation"


def safe_relative(value):
    path = Path(value)
    if not value or path.is_absolute() or path.root or path.drive or ".." in path.parts or "\\" in value or ":" in value:
        raise ValueError("Fixture paths must be safe relative paths.")
    return path


def fingerprint(root):
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob("*") if p.is_file()}


def run_validation():
    manifest_bytes = (FIXTURES / "manifest.json").read_bytes()
    manifest = json.loads(manifest_bytes)
    rows = []
    provenance = hashlib.sha256(manifest_bytes)
    for project in manifest["projects"]:
        safe_relative(project["id"])
        with tempfile.TemporaryDirectory(prefix="codepulse-project-validation-") as temporary:
            root = Path(temporary)
            for index, relative in enumerate(project["files"]):
                relative_path = safe_relative(relative)
                stored = FIXTURES / project["id"] / f"{index:03}.txt"
                if stored.is_symlink() or not stored.resolve().is_relative_to(FIXTURES.resolve()):
                    raise ValueError("Fixture source outside packaged fixtures.")
                content = stored.read_bytes()
                provenance.update((project["id"] + "/" + relative).encode())
                provenance.update(content)
                destination = root / relative_path
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(content)
            if project.get("oversized"):
                destination = root / safe_relative(project["oversized"])
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(b"#" * (analyzer.MAX_FILE_BYTES + 1))
            before = fingerprint(root)
            # Observer records parse attempts (including syntax failures), not code contents.
            examined = []
            original_parse = analyzer.ast.parse
            def observe(source, filename="<unknown>", *args, **kwargs):
                examined.append(filename)
                return original_parse(source, filename, *args, **kwargs)
            with patch.object(analyzer.ast, "parse", side_effect=observe):
                start = perf_counter()
                result = analyzer.analyze_project(str(root))
                elapsed = perf_counter() - start
            unchanged = before == fingerprint(root)
            if not unchanged:
                raise AssertionError("Validation source files changed during scanning.")
            actual = {(f["file"], f["issue_type"], f["line"]): f for f in result["findings"]}
            expected = {tuple(item[:3]): item[3] for item in project["expected"]}
            def location(key):
                return dict(file=key[0], rule=key[1], line=key[2])
            observations = []
            for key in sorted(actual):
                classification = expected.get(key, "false positive")
                observations.append(dict(**location(key), classification=classification,
                                         certainty=actual[key]["certainty"]))
            missed = [dict(**location(key), classification=expected[key]) for key in sorted(expected.keys() - actual.keys())]
            rows.append(dict(id=project["id"], category=project["category"], description=project["description"],
                             review=project["review"], files_examined=sorted(examined), summary=result["summary"],
                             findings_by_rule=dict(Counter(f["issue_type"] for f in result["findings"])),
                             observations=observations, missed_expectations=missed,
                             skipped_files=result["skipped_files"], warnings=result["warnings"],
                             execution_seconds=elapsed, source_files_unchanged=unchanged,
                             limitations=result["limitations"],
                             excluded_fixture_files=sorted(name for name in project["files"] if any(part.lower() in analyzer.SKIP for part in Path(name).parts))))
    return dict(version=manifest["version"], generated_at=datetime.now(timezone.utc).isoformat(),
                permission=manifest["permission"], real_projects_validated=0,
                dataset_sha256=provenance.hexdigest(),
                analyzer_sha256=hashlib.sha256(Path(analyzer.__file__).read_bytes()).hexdigest(),
                environment=dict(python=platform.python_version(), platform=platform.system()),
                timing="One measured scan per project; source reads, parsing and observer included; setup and hash checks excluded. No throughput claim.",
                limitations=["Authored synthetic project fixtures only, not real-project evidence or a representative sample.",
                             "Labels follow manual static review, not runtime correctness tests. No statistical generalization.",
                             "Excluded directories are omitted, not recorded as skipped files by the analyzer.",
                             "Native Windows junction behavior is not newly exercised by this procedure."], projects=rows)


if __name__ == "__main__":
    print(json.dumps(run_validation(), indent=2, ensure_ascii=True))
