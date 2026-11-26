"""Actual browser PDF download, with disposable profile, auth and history only."""
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import auth, history, main, saved_advice
from test_reports import snapshot_fixture, pdf_streams
import test_auth_browser as browser
from browser_support import run_chrome as actual_chrome

QA = r"""
addEventListener('load',async()=>{
 const check=(value,label)=>{if(!value)throw Error(label)};
 const wait=async(predicate)=>{for(let i=0;i<500;i++){if(predicate())return;await new Promise(r=>setTimeout(r,20))}throw Error('UI wait timed out')};
 const report=(data)=>{const out=document.createElement('pre');out.id='auth-qa-result';out.textContent=JSON.stringify(data);document.body.append(out)};
 try{
  const stage=sessionStorage.getItem('download-stage')||'login';
  if(stage==='login'){
   await wait(()=>!document.querySelector('#login-submit').disabled);
   document.querySelector('#login-identifier').value='fixture-owner';
   document.querySelector('#login-password').value=__PASSWORD__;
   sessionStorage.setItem('download-stage','download');
   document.querySelector('#login-form').requestSubmit();
  }else{
   await wait(()=>document.querySelector('#history-body button'));
   document.querySelector('#history-body button').click();
   await wait(()=>!document.querySelector('#report-controls').hidden);
   document.querySelector('#download-combined-pdf').click();
   await wait(()=>document.querySelector('#report-status').textContent.includes('download requested')||document.querySelector('#report-status').textContent.includes('Report unavailable'));
   check(!document.querySelector('#report-status').textContent.includes('Report unavailable'),document.querySelector('#report-status').textContent);
   await new Promise(r=>setTimeout(r,500));
   report({passed:true});
  }
 }catch(error){report({passed:false,error:String(error)})}
});
"""


@unittest.skipUnless(browser.CHROME.is_file(), "Installed Chrome unavailable")
class DownloadBrowserTests(unittest.TestCase):
    def run_actual_download(self, width):
        original_create = auth.Store.create_owner
        evidence = []
        def create_and_seed(store, *args, **kwargs):
            original_create(store, *args, **kwargs)
            root = store.path.parent
            snapshot = snapshot_fixture(root/'source-not-present')
            now = datetime.now(timezone.utc)
            scan = history.save_scan(snapshot, started_at=now, completed_at=now, db_path=root/'history.sqlite3')
            response = dict(model='qwen2.5-coder:1.5b', explanation='Saved advice in actual browser PDF.',suggested_fix='Review before editing',example_code='pass',verification='Review manually',disclaimer='Unverified illustrative advice')
            history.save_suggestion(scan['scan_id'],0,saved_advice.fingerprint(scan['scan_id'],0,snapshot['findings'][0]),response,db_path=root/'history.sqlite3')
        def chrome_with_downloads(args, **kwargs):
            profile = Path(next(value.split('=',1)[1] for value in args if value.startswith('--user-data-dir=')))
            downloads = profile.parent/'downloads'
            downloads.mkdir()
            result = actual_chrome(args,download_directory=downloads,**kwargs)
            self.assertEqual(result.network_reports,[dict(status=200,mime='application/pdf',disposition='attachment; filename="codepulse-scan-1-combined.pdf"')])
            files=list(downloads.glob('*.pdf'))
            self.assertEqual([p.name for p in files],['codepulse-scan-1-combined.pdf'],result.stdout[-1500:]+result.stderr[-1000:])
            content=files[0].read_bytes()
            self.assertTrue(content.startswith(b'%PDF-'))
            self.assertTrue(content.rstrip().endswith(b'%%EOF'))
            self.assertIn(b'Saved advice in actual browser PDF',pdf_streams(content))
            evidence.append(dict(filename=files[0].name,bytes=len(content)))
            return result
        with patch.object(auth.Store,'create_owner',new=create_and_seed),patch.object(browser,'QA',QA),patch.object(browser,'run_chrome',side_effect=chrome_with_downloads),patch.object(main,'analyze_project',side_effect=AssertionError('No scan')):
            browser.AuthBrowserTests().run_flow(width)
        self.assertEqual(len(evidence),1)

    def test_actual_combined_pdf_download_desktop(self):
        self.run_actual_download(1280)

    def test_actual_combined_pdf_download_narrow(self):
        self.run_actual_download(390)
