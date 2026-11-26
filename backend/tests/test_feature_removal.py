"""Simplified AI surface: isolated history/auth and mocked Ollama/browser tests."""
from html.parser import HTMLParser
import importlib.util
import json
import unittest
from unittest.mock import patch
import test_combined_reports as combined
import test_dashboard as dashboard
from app import main, history, ollama_client


class FeatureRemovalTests(unittest.TestCase):
    setUp = combined.CombinedReportTests.setUp
    fp = combined.CombinedReportTests.fp
    save = combined.CombinedReportTests.save
    snapshot = combined.CombinedReportTests.snapshot
    call = combined.CombinedReportTests.call
    generate = combined.CombinedReportTests.generate

    def test_removed_routes_are_404_without_source_model_or_history_access(self):
        before=self.db.read_bytes()
        with patch.object(main,'analyze_project',side_effect=AssertionError('No scan')),patch.object(main,'suggest',side_effect=AssertionError('No inference')),patch.object(history,'load_scan',side_effect=AssertionError('No snapshot read')):
            for action in ('context','explain','fix-preview'):
                path=f'/api/scans/{self.scan_id}/findings/0/{action}'
                with self.subTest(action=action):
                    self.assertEqual(self.call(path,'POST',{'finding_fingerprint':'0'*64,'context_hash':'0'*64})[0],404)
        self.assertEqual(self.db.read_bytes(),before)
        schema=json.loads(self.call('/openapi.json')[2])
        for path in schema['paths']:
            self.assertFalse(path.endswith(('/context','/explain','/fix-preview')),path)
        for name in ('code_context','explanation_quality','fix_preview'):
            self.assertIsNone(importlib.util.find_spec('app.'+name))

    def test_saved_suggest_a_fix_still_uses_local_qwen_and_saves_valid_advice(self):
        reply={'done':True,'message':{'content':json.dumps({k:combined.RESPONSE[k] for k in ('explanation','suggested_fix','example_code','verification')})}}
        with patch.object(ollama_client,'call',side_effect=[{'models':[{'name':combined.MODEL}]},reply]) as transport,patch.object(main,'analyze_project',side_effect=AssertionError('No scan')):
            code,_,body=self.generate()
        self.assertEqual(code,200,body);data=json.loads(body)
        self.assertTrue(data['saved']);self.assertEqual(data['model'],combined.MODEL)
        self.assertEqual(transport.call_args.args[0],'/api/chat')
        self.assertEqual(transport.call_args.args[1]['model'],'qwen2.5-coder:1.5b')
        prompt=json.loads(transport.call_args.args[1]['messages'][1]['content'])
        self.assertEqual(prompt,self.source['findings'][0])
        self.assertNotIn('source',prompt);self.assertNotIn('context_hash',prompt)
        self.assertEqual(self.snapshot()['ai_suggestions'][0]['response']['example_code'],combined.RESPONSE['example_code'])

    def test_existing_saved_advice_history_and_all_exports_unchanged(self):
        self.save();before=self.db.read_bytes();snapshot=self.snapshot()
        with patch.object(main,'suggest',side_effect=AssertionError('No generation in exports')),patch.object(main,'analyze_project',side_effect=AssertionError('No scan in exports')):
            for format in ('json','csv','pdf','pdf&include_ai=true'):
                code,headers,body=self.call(f'/api/scans/{self.scan_id}/report?format={format}')
                self.assertEqual(code,200);self.assertIn('attachment;',headers['content-disposition']);self.assertTrue(body)
                if format=='pdf&include_ai=true':self.assertIn(b'Synthetic AI explanation',combined.pdf_streams(body))
            code,_,body=self.call(f'/api/scans/{self.scan_id}')
            self.assertEqual(code,200);self.assertEqual(json.loads(body)['scan_id'],self.scan_id)
        self.assertEqual(self.snapshot(),snapshot);self.assertEqual(self.db.read_bytes(),before)

    def test_dashboard_only_references_present_assets_and_retains_shared_controls(self):
        code,_,body=self.call('/');self.assertEqual(code,200)
        for missing in (b'Explain with AI',b'Preview fix',b'ai-explanation-dialog',b'fix-preview-dialog',b'/static/js/explanation.js',b'/static/js/fix_preview.js',b'Scan Comparison',b'Trend Tracking',b'comparison.js',b'trends.js'):
            self.assertNotIn(missing,body)
        for present in (b'AI Fix Assistant',b'download-combined-pdf',b'download-json',b'download-csv',b'download-pdf',b'logout-button',b'history-body',b'path-help'):
            self.assertIn(present,body)
        class Assets(HTMLParser):
            def __init__(self):super().__init__();self.paths=[];self.ids=[]
            def handle_starttag(self,tag,attrs):
                a=dict(attrs)
                if 'id' in a:self.ids.append(a['id'])
                if tag=='script' and a.get('src'):self.paths.append(a['src'])
                if tag=='link' and a.get('rel')=='stylesheet':self.paths.append(a['href'])
        page=Assets();page.feed(body.decode('utf-8-sig'))
        self.assertEqual(len(page.ids),len(set(page.ids)))
        for path in page.paths:self.assertEqual(self.call(path)[0],200,path)
        for path in ('/static/js/explanation.js','/static/js/fix_preview.js'):self.assertEqual(self.call(path)[0],404)

    def test_removed_comparison_and_trend_routes_are_absent(self):
        before=self.db.read_bytes()
        schema=json.loads(self.call('/openapi.json')[2])
        self.assertNotIn('/api/scan-comparisons',schema['paths'])
        self.assertNotIn('/api/scan-trends',schema['paths'])
        for path in ('/api/scan-comparisons?baseline_id=1&current_id=2','/api/scan-trends?scan_id=1'):
            self.assertEqual(self.call(path)[0],404)
        for name in ('comparison','trends'):
            self.assertIsNone(importlib.util.find_spec('app.'+name))
        self.assertEqual(self.db.read_bytes(),before)


SETUP=dashboard.HISTORY_SETUP+r'''<script>
window.removalAdviceCalls=0;window.removalCopies=[];
window.removalCode="def illustrative():\n    return '<tag>'\n";
Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText:async text=>removalCopies.push(text)}});
const retainedFetch=window.fetch;
window.fetch=async(url,options={})=>{
 if(url==='/api/ollama/status')return {ok:true,json:async()=>({available:true,models:['qwen2.5-coder:1.5b'],message:'Reachable',inference:{}})};
 if(url.endsWith('/suggest')&&url.startsWith('/api/scans/')){
  if(new Headers(options.headers).get('X-CSRF-Token')!=='mock-session-csrf-token'||options.credentials!=='same-origin'||options.method!=='POST')throw Error('Suggestion security transport lost');
  const body=JSON.parse(options.body);removalAdviceCalls++;
  return {ok:true,json:async()=>({model:body.model,scan_id:1,finding_position:0,finding_fingerprint:body.finding_fingerprint,saved:true,generated_at:'2026-02-02T00:00:00Z',explanation:'Synthetic illustrative advice.',suggested_fix:'Review manually.',example_code:removalCode,verification:'Review and test manually.',disclaimer:'Unverified illustrative advice; nothing was applied.'})};
 }
 return retainedFetch(url,options);
};
</script>'''
QA=r'''(async()=>{
const check=(v,n)=>{if(!v)throw Error(n)},q=s=>document.querySelector(s);
const tick=()=>new Promise(r=>setTimeout(r,20));
const wait=async test=>{for(let i=0;i<300;i++){if(test())return;await tick()}throw Error('Retained suggestion UI timeout')};
await loadModels();await openScan(1);
check(getComputedStyle(document.body).backgroundColor==='rgb(11, 18, 32)','Dashboard dark background missing');
check(getComputedStyle(q('.panel')).backgroundColor==='rgb(17, 27, 45)','Dashboard dark panels missing');
check(!q('.explain-action,.preview-action,#ai-explanation-dialog,#fix-preview-dialog'),'Removed feature controls remain');
check(!document.querySelector('script[src*="explanation.js"],script[src*="fix_preview.js"]'),'Removed assets still requested');
check(q('#path-help')&&q('#history-body')&&q('#download-combined-pdf')&&q('#logout-button'),'Shared controls missing');
check(q('.ai-action')&&!q('.ai-action').disabled,'Suggest a fix unavailable');
q('.ai-action').click();await wait(()=>q('#ai-content .code-copy')&&!aiBusy);
check(removalAdviceCalls===1,'Suggestion not requested exactly once');
check(q('#ai-content').textContent.includes('AI advice saved')&&q('#ai-content').textContent.includes('Unverified illustrative advice'),'Saved suggestion/disclaimer lost');
check(q('#ai-content code').textContent===removalCode,'Illustrative code changed');
q('#ai-content .code-copy').click();await wait(()=>removalCopies.length===1);
check(removalCopies[0]===removalCode,'Wrong code copied');
check(!q('#ai-content tag'),'Code was interpreted as HTML');
check(q('#ai-content .illustrative-code').getBoundingClientRect().right<=innerWidth+1,'Retained code block overflows');
check(qaErrors.length===0,'Browser errors: '+qaErrors.join(','));
const out=document.createElement('pre');out.id='qa-result';out.textContent=JSON.stringify({passed:true});document.body.append(out);
})().catch(e=>{const out=document.createElement('pre');out.id='qa-result';out.textContent=JSON.stringify({passed:false,error:String(e),errors:qaErrors});document.body.append(out);});'''

@unittest.skipUnless(dashboard.CHROME.is_file(),'Installed Chrome unavailable; tests install nothing')
class SimplifiedDashboardTests(unittest.TestCase):
    def test_retained_suggestion_and_copy_desktop(self):dashboard.DashboardTests().run_browser(setup=SETUP,qa=QA,width=1280)
    def test_retained_suggestion_and_copy_mobile(self):dashboard.DashboardTests().run_browser(setup=SETUP,qa=QA,width=390)
