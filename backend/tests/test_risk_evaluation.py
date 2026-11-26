"""Stage 5 tests: deterministic scores and measured packaged fixtures only."""
import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app import risk_scoring as risk, evaluation, main, history, ollama_client
import test_reports as report_tests
from auth_support import authenticated_headers


class RiskTests(unittest.TestCase):
    def test_level_boundaries(self):
        for value,level in [(0,'Low'),(24,'Low'),(25,'Medium'),(49,'Medium'),(50,'High'),(74,'High'),(75,'Critical'),(100,'Critical')]:
            with self.subTest(value=value):self.assertEqual(risk.risk_level(value),level)
        for value in [-1,101,None,True,'90',float('nan')]:self.assertIsNone(risk.risk_level(value))

    def test_rule_scores_and_no_double_counting(self):
        for rule,score in [('syntax_error',90),('bare_except',65),('unused_import',30),('fixme',20),('todo',10)]:
            with self.subTest(rule=rule):
                self.assertEqual(risk.score_finding({'issue_type':rule,'severity':'error'})['score'],score)
                self.assertEqual(risk.score_finding({'issue_type':rule,'severity':'info','certainty':'confirmed'})['score'],score)

    def test_determinism_and_no_mutation(self):
        finding={'issue_type':'bare_except','severity':'warning'};before=deepcopy(finding)
        self.assertEqual(risk.score_finding(finding),risk.score_finding(finding))
        self.assertEqual(finding,before)
        self.assertIn('not a failure probability',risk.DISCLAIMER)

    def test_fallbacks_and_unexpected_fields(self):
        for value in [None,[],{},True,{'issue_type':[],'severity':{}},{'severity':'other'}]:
            result=risk.score_finding(value)
            self.assertEqual(result['score'],15)
            self.assertTrue(result['insufficient_evidence'])
        self.assertEqual(risk.score_finding({'severity':'error'})['score'],70)
        self.assertEqual(risk.score_finding({'severity':'warning'})['score'],40)
        self.assertEqual(risk.score_finding({'severity':'info'})['score'],10)

    def test_project_max_and_counts(self):
        result=risk.attach_risk({'findings':[{'issue_type':'todo'},{'issue_type':'bare_except'},{'issue_type':'bare_except'}]})['risk']
        self.assertEqual(result['summary']['score'],65)
        self.assertEqual(result['summary']['total_findings'],3)
        self.assertEqual(result['summary']['counts_by_level'],dict(Low=1,Medium=0,High=2,Critical=0))
        self.assertEqual(result['summary']['main_contributors'][0]['finding_index'],1)

    def test_clean_empty_and_missing_data(self):
        clean=risk.attach_risk({'findings':[],'summary':{'python_files_scanned':1,'partial':True}})['risk']['summary']
        self.assertEqual(clean['score'],0)
        self.assertIn('not proof',clean['explanation'])
        self.assertIn('partial',clean['explanation'])
        for value in [None,{}, {'findings':[]}, {'findings':{},'summary':{'python_files_scanned':1}}]:
            summary=risk.attach_risk(value)['risk']['summary']
            self.assertIsNone(summary['score'])
            self.assertIn('insufficient data',summary['explanation'])

    def test_original_snapshot_fields_preserved(self):
        snapshot=report_tests.snapshot_fixture(Path('example'));before=deepcopy(snapshot)
        result=risk.attach_risk(snapshot)
        self.assertEqual({k:v for k,v in result.items() if k!='risk'},before)
        self.assertEqual(snapshot,before)
        self.assertEqual(result['risk']['findings'][0]['finding_index'],0)

    def test_json_pdf_include_risk_csv_unchanged(self):
        snapshot=risk.attach_risk(report_tests.snapshot_fixture(Path('example')))
        content,_=main.render_report(snapshot,'json');self.assertEqual(json.loads(content)['risk'],snapshot['risk'])
        content,_=main.render_report(snapshot,'pdf');decoded=report_tests.pdf_streams(content)
        self.assertIn(b'Heuristic defect risk',decoded)
        self.assertIn(b'30 / 100',decoded)
        self.assertIn(b'heuristic-v1',decoded)
        original={k:v for k,v in snapshot.items() if k!='risk'}
        self.assertEqual(main.render_report(snapshot,'csv'),main.render_report(original,'csv'))


    def test_pdf_insufficient_data_is_explicit(self):
        snapshot=risk.attach_risk({'findings':[], 'summary':{'python_files_scanned':0}})
        content,_=main.render_report(snapshot,'pdf')
        self.assertIn(b'Unavailable',report_tests.pdf_streams(content))


class EvaluationTests(unittest.TestCase):
    def test_known_confusion_counts_and_metrics(self):
        result=evaluation.metrics(tp=3,fp=1,fn=2,tn=4)
        self.assertEqual((result['tp'],result['fp'],result['fn'],result['tn']),(3,1,2,4))
        self.assertEqual(result['precision'],.75);self.assertEqual(result['recall'],.6)
        self.assertAlmostEqual(result['f1'],2/3)

    def test_zero_denominators_are_unavailable(self):
        result=evaluation.metrics(0,0,0,5)
        self.assertIsNone(result['precision']);self.assertIsNone(result['recall']);self.assertIsNone(result['f1'])
        self.assertIsNone(evaluation.metrics(0,0,2)['precision'])
        self.assertEqual(evaluation.metrics(0,0,2)['f1'],0)

    def test_exact_line_matching_and_duplicates(self):
        truth=[dict(issue_type='todo',line=1)]
        self.assertEqual(evaluation.match_findings(truth,truth*2),evaluation.metrics(1,0,0))
        self.assertEqual(evaluation.match_findings(truth,[dict(issue_type='todo',line=2)]),evaluation.metrics(0,1,1))

    def test_actual_benchmark_and_repeatability(self):
        with patch.object(history,'save_scan',side_effect=AssertionError('No real history')),patch.object(ollama_client,'call',side_effect=AssertionError('No AI')):
            first=evaluation.run_benchmark(dataset="synthetic-v1");second=evaluation.run_benchmark(dataset="synthetic-v1")
        first.pop("timing");second.pop("timing")
        self.assertEqual(first,second)
        self.assertEqual(first['sample_size'],18);self.assertEqual(first['classification_units'],90)
        self.assertEqual(first['classification'],evaluation.metrics(8,1,1,80))
        self.assertEqual(first['exact_location'],evaluation.metrics(8,1,1))
        self.assertEqual(first['duplicates_ignored'],0)
        mismatches={c['case'] for c in first['cases'] if c['exact_matches']['fp'] or c['exact_matches']['fn']}
        self.assertEqual(mismatches,{'rebinding_known_limit','dynamic_known_limit'})

    def test_benchmark_failures_are_explicit(self):
        with patch.object(evaluation,'BENCHMARK',Path('missing-packaged-fixtures')):
            with self.assertRaises(evaluation.EvaluationError):evaluation.run_benchmark()


class RiskAPITests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='codepulse-risk-test-');self.addCleanup(self.temp.cleanup)
        self.auth_headers=authenticated_headers(self, self.temp.name)
        self.db=Path(self.temp.name)/'history.sqlite3'
        patcher=patch.object(main.app.state,'history_db_path',self.db,create=True);patcher.start();self.addCleanup(patcher.stop)

    def get(self,url,**kwargs):
        return report_tests.ReportEndpointTests.get(self,url,**kwargs)

    def test_saved_snapshot_derived_risk_does_not_change_storage(self):
        snapshot=report_tests.snapshot_fixture(Path(self.temp.name)/'example')
        now=datetime.now(timezone.utc);snapshot.update(history.save_scan(snapshot,started_at=now,completed_at=now,db_path=self.db))
        before=self.db.read_bytes()
        status,_,content=self.get(f'/api/scans/{snapshot["scan_id"]}')
        self.assertEqual(status,200);self.assertEqual(json.loads(content),risk.attach_risk(snapshot))
        self.assertNotIn('risk',history.load_scan(snapshot['scan_id'],db_path=self.db))
        self.assertEqual(self.db.read_bytes(),before)

    def test_evaluation_endpoint_local_and_isolated(self):
        with patch.object(history,'save_scan',side_effect=AssertionError('No storage')),patch.object(ollama_client,'call',side_effect=AssertionError('No AI')):
            status,_,content=self.get('/api/evaluation')
        self.assertEqual(status,200);self.assertEqual(json.loads(content)['sample_size'],40)
        self.assertFalse(self.db.exists())
        for kwargs in [dict(origin='https://untrusted.example'),dict(host='untrusted.example'),dict(client='192.0.2.1')]:
            self.assertEqual(self.get('/api/evaluation',**kwargs)[0],403)

    def test_evaluation_error_handling(self):
        with patch.object(main,'run_benchmark',side_effect=evaluation.EvaluationError('private')):
            status,_,content=self.get('/api/evaluation')
            self.assertEqual(status,503);self.assertNotIn('private',json.loads(content)['detail'])
