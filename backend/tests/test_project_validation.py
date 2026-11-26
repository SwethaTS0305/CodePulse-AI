"""Stage 7 project-level validation. No real history or model access."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import analyzer, project_validation, history, ollama_client


class ProjectValidationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with patch.object(history, "save_scan", side_effect=AssertionError("No persistence")), patch.object(ollama_client, "suggest", side_effect=AssertionError("No AI")):
            cls.result = project_validation.run_validation()

    def test_three_categories_and_no_real_projects(self):
        self.assertEqual(self.result["real_projects_validated"], 0)
        self.assertEqual({p["category"] for p in self.result["projects"]}, {"known issues", "clean", "complex structure"})
        for row in self.result["projects"]:
            self.assertTrue(row["source_files_unchanged"])
            self.assertEqual(len(row["files_examined"]), row["summary"]["python_files_scanned"])
            self.assertGreaterEqual(row["execution_seconds"], 0)

    def test_manually_reviewed_controlled_expectations(self):
        row = self.result["projects"][0]
        self.assertEqual(row["findings_by_rule"], dict(syntax_error=1, unused_import=1, todo=1, fixme=1, bare_except=1))
        self.assertEqual(row["missed_expectations"], [])
        self.assertEqual(sum(f["classification"] == "confirmed defect" for f in row["observations"]), 1)
        self.assertNotIn("false positive", [f["classification"] for f in row["observations"]])

    def test_clean_project(self):
        row = self.result["projects"][1]
        self.assertEqual(row["summary"]["python_files_scanned"], 2)
        self.assertEqual(row["observations"], [])
        self.assertFalse(row["summary"]["partial"])

    def test_structured_project_known_limitations_and_exclusions(self):
        row = self.result["projects"][2]
        self.assertEqual(row["files_examined"], ["src/pkg/__init__.py", "src/pkg/worker.py", "tests/test static.py", "tools/rebound.py"])
        self.assertEqual(len(row["excluded_fixture_files"]), 5)
        self.assertEqual(row["skipped_files"], [dict(file="generated/large.py", reason="File exceeds 512 KiB.")])
        self.assertTrue(row["summary"]["partial"])
        self.assertEqual(row["observations"], [dict(file="src/pkg/worker.py", rule="unused_import", line=1, classification="false positive", certainty="heuristic")])
        self.assertEqual(row["missed_expectations"], [dict(file="tools/rebound.py", rule="unused_import", line=1, classification="potential issue")])

    def test_report_does_not_include_source_or_temporary_paths(self):
        text = json.dumps(self.result)
        for forbidden in ("Fixture must never execute", 'globals()[', 'def broken(', 'project_path', 'explanation'):
            self.assertNotIn(forbidden, text)

    def test_fixture_path_traversal_rejected(self):
        for value in ("../private", "C:/private", "/private", "x/../../private", "x\\private", ""):
            with self.subTest(value=value), self.assertRaises(ValueError):
                project_validation.safe_relative(value)

    def test_file_count_limit_without_source_mutation(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in ("a.py", "b.py"):
                (root/name).write_text('raise RuntimeError("Do not execute")')
            before = project_validation.fingerprint(root)
            with patch.object(analyzer, "MAX_FILES", 1):
                result = analyzer.analyze_project(folder)
            self.assertEqual(result["summary"]["python_files_scanned"], 1)
            self.assertTrue(result["summary"]["partial"])
            self.assertEqual(before, project_validation.fingerprint(root))

    def test_read_error_and_invalid_paths(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root/"bad.py").write_bytes(b"\xff")
            result = analyzer.analyze_project(folder)
            self.assertEqual(result["summary"]["python_files_scanned"], 0)
            self.assertEqual(result["skipped_files"][0]["reason"], "Unable to read or decode Python source.")
            with self.assertRaises(ValueError):
                analyzer.analyze_project(str(root/"missing"))
        with self.assertRaises(ValueError):
            analyzer.analyze_project("relative-path")
