"""Research validation regressions, using controlled fixtures and no real history."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app import analyzer, evaluation, reference_rules, history, ollama_client


class ValidationTests(unittest.TestCase):
    def test_expanded_labels_balanced_and_explained(self):
        manifest=json.loads((evaluation.BENCHMARK/'labels.json').read_text())
        self.assertEqual(len(manifest['cases']),40)
        self.assertEqual(sum(bool(c['expected']) for c in manifest['cases']),20)
        self.assertEqual(len({c['id'] for c in manifest['cases']}),40)
        for case in manifest['cases']:
            self.assertTrue(case['rationale'])
            self.assertEqual(set(case['rule_reasons']),set(manifest['rules']))
            self.assertTrue(all(case['rule_reasons'].values()))
            lines=(evaluation.BENCHMARK/'cases'/(case['id']+'.py.txt')).read_text().splitlines()
            for label in case['expected']:
                self.assertTrue(label['reason'])
                self.assertGreaterEqual(label['line'],1);self.assertLessEqual(label['line'],len(lines))

    def test_two_known_errors_minimal_reproductions(self):
        for name,expected,actual in [
            ('rebinding_known_limit',[('unused_import',1)],[]),
            ('dynamic_known_limit',[],[('unused_import',1)]),
            ('alias_rebinding_regression',[('unused_import',1)],[]),
            ('dynamic_math_regression',[],[('unused_import',1)])]:
            with self.subTest(name=name),tempfile.TemporaryDirectory(prefix='codepulse-validation-') as folder:
                source=(evaluation.BENCHMARK/'cases'/(name+'.py.txt')).read_bytes()
                (Path(folder)/'fixture.py').write_bytes(source)
                result=analyzer.analyze_project(folder)
                self.assertEqual([(f['issue_type'],f['line']) for f in result['findings']],actual)
                labels=json.loads((evaluation.BENCHMARK/'labels.json').read_text())
                case=next(c for c in labels['cases'] if c['id']==name)
                self.assertEqual([(f['issue_type'],f['line']) for f in case['expected']],expected)

    def test_reference_and_current_do_not_execute_code(self):
        with tempfile.TemporaryDirectory(prefix='codepulse-nonexecution-') as folder:
            path=Path(folder)/'fixture.py'
            path.write_text('raise RuntimeError("NEVER execute fixture programs")\n')
            self.assertEqual(analyzer.analyze_project(folder)['findings'],[])
            self.assertEqual(reference_rules.analyze_project(folder)['findings'],[])

    def test_expanded_measurements_and_methods(self):
        result=evaluation.run_benchmark(repeats=1)
        self.assertEqual((result['sample_size'],result['classification_units']), (40,200))
        self.assertEqual(result['classification'],evaluation.metrics(19,3,2,176))
        self.assertEqual(result['exact_location'],evaluation.metrics(19,3,2))
        reference=result['comparison']['systems']['reference']
        self.assertEqual(reference['classification'],evaluation.metrics(16,0,5,179))
        self.assertEqual(reference['exact_location'],evaluation.metrics(16,0,5))
        self.assertFalse(result['comparison']['historical_baseline_available'])
        self.assertEqual(result['comparison']['reference_name'],'filewide-reference-v1')
        self.assertEqual(result['per_rule']['unused_import']['classification'],evaluation.metrics(7,3,2,28))
        self.assertEqual(reference['per_rule']['unused_import']['classification'],evaluation.metrics(4,0,5,31))
        for system in result['comparison']['systems'].values():
            self.assertEqual(set(system['per_rule']),set(result['rules']))
            self.assertEqual(sum(r['classification']['tp'] for r in system['per_rule'].values()),system['classification']['tp'])
            self.assertIsNone(system['exact_location']['tn'])
        self.assertEqual({c['case'] for c in result['errors']['false_positives']},
                         {'dynamic_known_limit','dynamic_math_regression','nested_global_use'})

    def test_repeatability_excludes_wall_clock_timing(self):
        with patch.object(history,'save_scan',side_effect=AssertionError('No storage')),patch.object(ollama_client,'call',side_effect=AssertionError('No AI')):
            first=evaluation.run_benchmark(repeats=2);second=evaluation.run_benchmark(repeats=2)
        for result in [first,second]:
            timing=result.pop('timing')
            self.assertEqual(timing['repeats'],2)
            self.assertEqual(timing['warmups_per_fixture_system'],1)
            for system in timing['systems'].values():
                self.assertEqual(len(system['seconds']),2)
                self.assertTrue(all(value>=0 for value in system['seconds']))
                self.assertAlmostEqual(system['mean_seconds'],sum(system['seconds'])/2)
                self.assertLessEqual(system['min_seconds'],system['max_seconds'])
        self.assertEqual(first,second)

    def test_legacy_dataset_unchanged_measurements(self):
        result=evaluation.run_benchmark(dataset='synthetic-v1',repeats=1)
        self.assertEqual(result['dataset_sha256'],'0af55720b89c2743e19d97dcb9d2b1172f2755963a197444d661285ac433557a')
        self.assertEqual(result['sample_size'],18)
        self.assertEqual(result['classification'],evaluation.metrics(8,1,1,80))

    def test_invalid_evaluation_options(self):
        for kwargs in [dict(repeats=0),dict(repeats=21),dict(repeats=True),dict(dataset='../untrusted')]:
            with self.subTest(kwargs=kwargs),self.assertRaises(evaluation.EvaluationError):
                evaluation.run_benchmark(**kwargs)

    def test_predictions_outside_rule_scope_not_silently_ignored(self):
        result=dict(summary=dict(partial=False,python_files_scanned=1),findings=[dict(issue_type='unexpected',line=1)])
        with patch.object(evaluation,'analyze_project',return_value=result),self.assertRaises(evaluation.EvaluationError):
            evaluation.run_benchmark(repeats=1)
