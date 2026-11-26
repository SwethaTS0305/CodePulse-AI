"""Local report serialization and HTTP tests; only temporary snapshots."""
import asyncio
from copy import deepcopy
import csv
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import history, main, reports
from auth_support import authenticated_headers
from app.risk_scoring import attach_risk


def snapshot_fixture(project):
    text = 'caf' + chr(233) + ' ' + chr(0x4fee)
    return dict(project_path=str(project), summary=dict(python_files_scanned=1,total_lines_scanned=2,
                issues_detected=1,severity=dict(error=0,warning=1,info=0),skipped_files=1,partial=True),
                findings=[dict(file='folder/example.py',line=2,severity='warning',issue_type='unused_import',
                               certainty='heuristic',explanation=text + ', "quoted"\nsecond line')],
                skipped_files=[dict(file='large.py',reason='Too large')],warnings=['Partial scan'],
                recommendations=['Review before removing'],limitations=['Heuristic only'])


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.snapshot = snapshot_fixture(Path('example'))

    def test_json_complete_unicode_unmodified(self):
        before = deepcopy(self.snapshot)
        content,mime = reports.render_report(self.snapshot,'json')
        self.assertEqual(mime,'application/json')
        self.assertEqual(json.loads(content),before)
        self.assertIn(chr(0x4fee).encode('utf-8'),content)
        self.assertEqual(self.snapshot,before)

    def test_csv_unicode_quoting_and_order(self):
        second = deepcopy(self.snapshot['findings'][0]);second.update(file='a.py',line=None)
        self.snapshot['findings'].append(second)
        content,mime = reports.render_report(self.snapshot,'csv')
        self.assertEqual(mime,'text/csv')
        self.assertTrue(content.startswith(b'\xef\xbb\xbf'))
        rows = list(csv.DictReader(io.StringIO(content.decode('utf-8-sig'),newline='')))
        self.assertEqual(list(rows[0]),list(reports.CSV_FIELDS))
        self.assertEqual(rows[0]['explanation'],self.snapshot['findings'][0]['explanation'])
        self.assertEqual([r['file'] for r in rows],['folder/example.py','a.py'])
        self.assertEqual(rows[1]['line'],'')

    def test_formula_cells_protected_in_every_string_column(self):
        for value in ['=1+1','+SUM(A1:A2)','-1+2','@SUM(A1)','  =1','\t=1','\r=1','\n=1',chr(0xfeff)+'=1']:
            with self.subTest(value=value):
                for field in reports.CSV_FIELDS:
                    if field=='line':continue
                    result=deepcopy(self.snapshot);result['findings'][0][field]=value
                    content,_=reports.render_report(result,'csv')
                    row=next(csv.DictReader(io.StringIO(content.decode('utf-8-sig'),newline='')))
                    self.assertEqual(row[field],"'"+value)
                    self.assertEqual(json.loads(reports.render_report(result,'json')[0])['findings'][0][field],value)

    def test_safe_text_and_zero_findings(self):
        self.assertEqual(reports.safe_csv_cell('file-name.py'),'file-name.py')
        self.snapshot['findings']=[]
        content,_=reports.render_report(self.snapshot,'csv')
        self.assertEqual(list(csv.reader(io.StringIO(content.decode('utf-8-sig')))),[list(reports.CSV_FIELDS)])
        self.assertEqual(json.loads(reports.render_report(self.snapshot,'json')[0])['findings'],[])

    def test_serializer_rejects_unsupported_format(self):
        with self.assertRaises(ValueError):reports.render_report(self.snapshot,'xlsx')



def pdf_streams(content):
    """Decode ReportLab's content streams without another test dependency."""
    import base64
    import re
    import zlib
    streams = []
    for match in re.finditer(rb'stream\r?\n(.*?)endstream', content, re.S):
        raw = match.group(1).strip()
        try:
            decoded = zlib.decompress(raw)
        except zlib.error:
            try:
                decoded = zlib.decompress(base64.a85decode(raw, adobe=True))
            except (ValueError, zlib.error):
                decoded = raw
        streams.append(decoded)
    return b'\n'.join(streams)


class PDFReportTests(unittest.TestCase):
    def setUp(self):
        self.snapshot = snapshot_fixture(Path('example-project'))
        self.snapshot.update(scan_id=7, started_at='2026-01-02T03:04:00+00:00',
                             completed_at='2026-01-02T03:04:05+00:00',duration_seconds=5.0)

    def test_pdf_structure_and_report_sections(self):
        import re
        original=deepcopy(self.snapshot)
        content,mime=reports.render_report(self.snapshot,'pdf')
        self.assertEqual(mime,'application/pdf')
        self.assertTrue(content.startswith(b'%PDF-'))
        self.assertTrue(content.rstrip().endswith(b'%%EOF'))
        self.assertGreater(len(content),5000)
        offset=int(re.search(rb'startxref\s+(\d+)',content).group(1))
        self.assertEqual(content[offset:offset+4],b'xref')
        self.assertIn(b'/Type /Catalog',content)
        decoded=pdf_streams(content)
        for token in [b'CodePulse AI report',b'example-project',b'Scan ID: 7',b'2026-01-02T03:04:05',
                      b'5.000 seconds',b'Partial coverage',b'Summary',b'Findings',b'warning',b'folder/example.py',
                      b'Line: 2',b'Skipped files',b'large.py',b'Too large',b'Warnings',b'Partial scan',
                      b'Recommendations',b'Review before removing',b'Limitations',b'Heuristic only',b'Generated',b'Page 1']:
            with self.subTest(token=token):self.assertIn(token,decoded)
        self.assertEqual(self.snapshot,original)

    def test_embedded_font_unicode_and_visible_fallback(self):
        content,_=reports.render_report(self.snapshot,'pdf')
        self.assertIn(b'/FontFile2',content)
        decoded=pdf_streams(content)
        self.assertIn(b'00E9',decoded.upper())
        self.assertIn(b'[U+4FEE]',decoded)
        self.assertIn(b'Font coverage',decoded)
        self.assertIn(chr(0x4fee),json.loads(reports.render_report(self.snapshot,'json')[0])['findings'][0]['explanation'])

    def test_untrusted_markup_and_control_characters_are_literal(self):
        import urllib.request
        self.snapshot['findings'][0]['explanation']='<img src="https://untrusted.example/image.png"/><b>literal</b> & text'+chr(0)
        with patch.object(urllib.request,'urlopen',side_effect=AssertionError('No network')):
            content,_=reports.render_report(self.snapshot,'pdf')
        decoded=pdf_streams(content)
        import re
        # Escaped markup is correctly emitted as separate PDF text fragments.
        literal_text=b''.join(re.findall(rb'\(((?:\\.|[^\\)])*)\)\s*Tj',decoded))
        self.assertTrue(b'<img' in literal_text, 'Literal image markup missing')
        self.assertTrue(b'<b>literal</b>' in literal_text, 'Literal markup missing')
        self.assertIn(b'[U+0000]',literal_text)

    def test_zero_findings_and_missing_optional_values(self):
        content,_=reports.render_report({'scan_id':1},'pdf')
        decoded=pdf_streams(content)
        self.assertIn(b'No findings recorded',decoded)
        self.assertIn(b'Not recorded',decoded)
        self.assertNotIn(b'Font coverage',decoded)

    def test_long_paths_descriptions_and_multiple_pages(self):
        import re
        finding=deepcopy(self.snapshot['findings'][0])
        finding['file']='folder/'+'long_segment_'*600+'.py'
        finding['explanation']='LongDescriptionWithoutSpaces'*700
        finding['recommendations']=['Review this finding']
        self.snapshot['findings']=[finding]+[dict(finding,file=f'file_{i}.py',explanation='Detailed finding. '*30) for i in range(40)]
        content,_=reports.render_report(self.snapshot,'pdf')
        pages=len(re.findall(rb'/Type\s*/Page\b',content))
        self.assertGreater(pages,2)
        self.assertIn(('Page '+str(pages)).encode(),pdf_streams(content))
        self.assertIn(b'Finding recommendation',pdf_streams(content))

    def test_missing_dependency_preserves_other_formats(self):
        with patch.dict(sys.modules,{'reportlab':None}):
            with self.assertRaises(reports.ReportUnavailable):reports.render_report(self.snapshot,'pdf')
            self.assertEqual(reports.render_report(self.snapshot,'json')[1],'application/json')
            self.assertEqual(reports.render_report(self.snapshot,'csv')[1],'text/csv')

    def test_generation_failure_is_wrapped(self):
        with patch('reportlab.platypus.SimpleDocTemplate.build',side_effect=RuntimeError('private implementation detail')):
            with self.assertRaises(reports.ReportError) as exc:reports.render_report(self.snapshot,'pdf')
        self.assertNotIn('private implementation detail',str(exc.exception))


class ReportEndpointTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='codepulse-report-test-')
        self.addCleanup(self.temp.cleanup)
        self.auth_headers=authenticated_headers(self, self.temp.name)
        self.db=Path(self.temp.name)/'history.sqlite3'
        patcher=patch.object(main.app.state,'history_db_path',self.db,create=True)
        patcher.start();self.addCleanup(patcher.stop)
        self.snapshot=snapshot_fixture(Path(self.temp.name)/'project-no-longer-present')
        now=datetime.now(timezone.utc)
        self.snapshot.update(history.save_scan(self.snapshot,started_at=now,completed_at=now,db_path=self.db))
        self.scan_id=self.snapshot['scan_id']

    def get(self,url,*,host='127.0.0.1:8000',origin='http://127.0.0.1:8000',client='127.0.0.1'):
        parsed=urlsplit(url);messages=[]
        scope=dict(type='http',asgi={'version':'3.0','spec_version':'2.4'},http_version='1.1',method='GET',scheme='http',
                   path=parsed.path,raw_path=parsed.path.encode(),query_string=parsed.query.encode(),root_path='',
                   headers=[(b'host',host.encode()),(b'origin',origin.encode()),*self.auth_headers],server=('127.0.0.1',8000),client=(client,1234))
        async def receive():return {'type':'http.request','body':b'','more_body':False}
        async def send(message):messages.append(message)
        asyncio.run(main.app(scope,receive,send))
        start=next(m for m in messages if m['type']=='http.response.start')
        return start['status'],{k.decode():v.decode() for k,v in start['headers']},b''.join(m.get('body',b'') for m in messages)

    def test_json_and_csv_headers_and_contents(self):
        for fmt in ['json','csv']:
            with self.subTest(fmt=fmt):
                status,headers,body=self.get(f'/api/scans/{self.scan_id}/report?format={fmt}')
                self.assertEqual(status,200)
                self.assertEqual(headers['content-disposition'],f'attachment; filename="codepulse-scan-{self.scan_id}.{fmt}"')
                self.assertEqual(headers['x-content-type-options'],'nosniff')
                self.assertEqual(headers['cache-control'],'no-store')
                self.assertTrue(headers['content-type'].startswith('application/json' if fmt=='json' else 'text/csv'))
                if fmt=='json':self.assertEqual(json.loads(body),attach_risk(self.snapshot))
                else:self.assertEqual(len(list(csv.DictReader(io.StringIO(body.decode('utf-8-sig'))))),1)
        self.assertEqual(json.loads(self.get(f'/api/scans/{self.scan_id}/report')[2]),attach_risk(self.snapshot))

    def test_export_never_reads_source_or_calls_analyzer_or_ai(self):
        before=self.db.read_bytes()
        with patch.object(main,'analyze_project',side_effect=AssertionError('No scanning')),patch.object(main,'suggest',side_effect=AssertionError('No AI')),patch.object(main,'ollama_models',side_effect=AssertionError('No model calls')),patch.object(Path,'open',side_effect=AssertionError('No source reads')):
            for fmt in ['json','csv']:
                self.assertEqual(self.get(f'/api/scans/{self.scan_id}/report?format={fmt}')[0],200)
        self.assertEqual(self.db.read_bytes(),before)

    def test_unknown_scan_and_invalid_parameters(self):
        for fmt in ['json','csv']:
            self.assertEqual(self.get('/api/scans/999999/report?format='+fmt)[0],404)
        for path in ['/api/scans/0/report','/api/scans/nope/report','/api/scans/9223372036854775808/report',f'/api/scans/{self.scan_id}/report?format=xlsx',f'/api/scans/{self.scan_id}/report?format=JSON',f'/api/scans/{self.scan_id}/report?format=']:
            with self.subTest(path=path):self.assertEqual(self.get(path)[0],422)

    def test_local_access_restrictions(self):
        for kwargs in [dict(origin='https://untrusted.example'),dict(host='untrusted.example'),dict(client='192.0.2.1')]:
            with self.subTest(kwargs=kwargs):self.assertEqual(self.get(f'/api/scans/{self.scan_id}/report',**kwargs)[0],403)

    def test_database_failure_and_zero_findings(self):
        with patch.object(history,'load_scan',side_effect=history.HistoryError('private')):
            self.assertEqual(self.get(f'/api/scans/{self.scan_id}/report')[0],503)
        empty=deepcopy(self.snapshot);empty['findings']=[]
        now=datetime.now(timezone.utc)
        metadata=history.save_scan(empty,started_at=now,completed_at=now,db_path=self.db)
        status,_,body=self.get(f'/api/scans/{metadata["scan_id"]}/report?format=csv')
        self.assertEqual(status,200)
        self.assertEqual(list(csv.reader(io.StringIO(body.decode('utf-8-sig')))),[list(reports.CSV_FIELDS)])


    def test_pdf_http_headers_and_saved_content(self):
        status,headers,body=self.get(f'/api/scans/{self.scan_id}/report?format=pdf')
        self.assertEqual(status,200)
        self.assertEqual(headers['content-type'],'application/pdf')
        self.assertEqual(headers['content-disposition'],f'attachment; filename="codepulse-scan-{self.scan_id}.pdf"')
        self.assertEqual(headers['cache-control'],'no-store')
        self.assertTrue(body.startswith(b'%PDF-'))
        self.assertIn(b'Partial scan',pdf_streams(body))
        self.assertIn(b'large.py',pdf_streams(body))

    def test_pdf_unknown_id_and_access_restrictions(self):
        self.assertEqual(self.get('/api/scans/99999/report?format=pdf')[0],404)
        for kwargs in [dict(origin='https://untrusted.example'),dict(host='untrusted.example'),dict(client='192.0.2.1')]:
            with self.subTest(kwargs=kwargs):self.assertEqual(self.get(f'/api/scans/{self.scan_id}/report?format=pdf',**kwargs)[0],403)

    def test_pdf_uses_only_saved_data_and_bundled_fonts(self):
        import builtins
        original_open=builtins.open
        before=self.db.read_bytes()
        def guarded_open(file,*args,**kwargs):
            if isinstance(file,(str,Path)) and str(file).startswith(self.snapshot['project_path']):
                raise AssertionError('No project source access')
            return original_open(file,*args,**kwargs)
        with patch.object(main,'analyze_project',side_effect=AssertionError('No scanning')),patch.object(main,'suggest',side_effect=AssertionError('No AI')),patch.object(main,'ollama_models',side_effect=AssertionError('No model calls')),patch.object(builtins,'open',side_effect=guarded_open):
            self.assertEqual(self.get(f'/api/scans/{self.scan_id}/report?format=pdf')[0],200)
        self.assertEqual(self.db.read_bytes(),before)

    def test_pdf_dependency_and_generation_errors(self):
        with patch.dict(sys.modules,{'reportlab':None}):
            status,_,body=self.get(f'/api/scans/{self.scan_id}/report?format=pdf')
            self.assertEqual(status,503)
            self.assertIn('ReportLab',json.loads(body)['detail'])
        with patch('reportlab.platypus.SimpleDocTemplate.build',side_effect=RuntimeError('private path')),self.assertLogs('app.main',level='ERROR'):
            status,_,body=self.get(f'/api/scans/{self.scan_id}/report?format=pdf')
            self.assertEqual(status,500)
            self.assertIn('PDF report generation failed',json.loads(body)['detail'])
            self.assertNotIn('private path',json.loads(body)['detail'])
        self.assertEqual(self.get(f'/api/scans/{self.scan_id}/report?format=json')[0],200)
