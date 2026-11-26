"""Optional installed-Chrome regression test; mocked fetch, no GPU/network APIs."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import html
import json
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import unittest
from browser_support import run_chrome, disposable_profile

ROOT = Path(__file__).resolve().parents[2]
CHROME = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")
SETUP = """<script>
window.qaErrors=[];addEventListener('error',e=>qaErrors.push(e.message));addEventListener('unhandledrejection',e=>qaErrors.push(String(e.reason)));
window.qaMode='unverified';window.qaCount=0;window.qaResolve=null;
window.fetch=async(url,options={})=>{
 if(url==='/api/auth/session')return {ok:true,json:async()=>({authenticated:true,csrf_token:'mock-session-csrf-token'})};
 if(url==='/api/ollama/status')return {ok:true,json:async()=>({available:true,models:['test:one','test:two'],message:'Reachable',inference:{'test:one':{state:qaMode,tested_at:null,error:qaMode==='failed'?'CUDA failed':null}}})};
 if(url.startsWith('/api/scans?'))return {ok:true,json:async()=>({scans:[],total:0,limit:20,offset:0})};
 if(url==='/api/analyze')return {ok:true,json:async()=>({project_path:'fixture',summary:{python_files_scanned:1,total_lines_scanned:1,issues_detected:1,severity:{error:0,warning:1,info:0},partial:false},findings:[{file:'test.py',line:1,severity:'warning',issue_type:'unused_import',certainty:'heuristic',explanation:'Review'}],recommendations:[],warnings:[],skipped_files:[],limitations:[]})};
 if(url==='/api/ollama/suggest'){qaCount++;return await new Promise(resolve=>qaResolve=resolve);}
 throw Error('Unexpected fetch');
};</script>"""
QA = r"""(async()=>{
const checks=[];function check(v,n){if(!v)throw Error(n);checks.push(n);}const tick=()=>new Promise(r=>setTimeout(r,10));
await loadModels();const card=document.querySelector('.ollama-controls');
check(card.dataset.state==='checking'&&document.querySelector('#ollama-status').textContent==='Inference not verified','unverified is not green');
qaMode='failed';await loadModels();check(card.dataset.state==='offline'&&document.querySelector('#assistant-hint').textContent==='CUDA failed','failed inference shown');
qaMode='passed';await loadModels();check(card.dataset.state==='connected','verified inference green');
modelSelect.value='test:two';modelSelect.dispatchEvent(new Event('change'));check(card.dataset.state==='checking','status tied to selected model');
await loadModels();check(modelSelect.value==='test:two','refresh preserves model');
aiBusy=true;document.querySelector('#project-path').value='fixture';form.dispatchEvent(new Event('submit',{cancelable:true}));await tick();
check(document.querySelector('.ai-action').disabled,'new findings disabled during active AI request');
aiBusy=false;updateAIActions();check(!document.querySelector('.ai-action').disabled,'buttons recover');
const finding={file:'test.py',line:1,severity:'warning',issue_type:'unused_import',certainty:'heuristic',explanation:'Review'};
const pending=getSuggestion(finding);await tick();await getSuggestion(finding);check(qaCount===1,'duplicate request blocked');
analysisVersion++;document.querySelector('#ai-suggestion').hidden=true;
qaResolve({ok:true,json:async()=>({model:'test:two',explanation:'Example',suggested_fix:'Review',example_code:'pass',verification:'Run tests',disclaimer:'Review'})});await pending;
check(document.querySelector('#ai-suggestion').hidden&&document.querySelector('#ai-content').textContent==='','stale response not rendered');
check(!aiBusy&&!document.querySelector('.ai-action').disabled,'request state restored');
check(!document.querySelector('#analyze-button').textContent.includes('?'),'label corrected');
check(qaErrors.length===0,'no JS syntax/runtime errors');
const out=document.createElement('pre');out.id='qa-result';out.textContent=JSON.stringify({passed:true,checks});document.body.replaceChildren(out);
})().catch(e=>{const out=document.createElement('pre');out.id='qa-result';out.textContent=JSON.stringify({passed:false,error:String(e),errors:qaErrors});document.body.replaceChildren(out);});"""


HISTORY_SETUP = SETUP + r"""<script>
window.historyMode='data';window.qaOpenError=false;window.qaReportError=false;window.qaDetailPending=false;
window.qaRequests=[];window.qaDownloads=[];window.qaHistoryResolve=null;window.qaDetailResolve=null;
window.qaSnapshot={scan_id:1,completed_at:'2026-01-02T03:04:05.000000+00:00',project_path:'C:/fixture',summary:{python_files_scanned:2,total_lines_scanned:10,issues_detected:1,severity:{error:0,warning:1,info:0},partial:true},findings:[{file:'<img src=x onerror="window.qaInjected=true">',line:2,severity:'warning',issue_type:'unused_import',certainty:'heuristic',explanation:'<script>untrusted</'+'script>'}],recommendations:['Review <b>text</b>'],warnings:['Partial coverage'],skipped_files:[{file:'large.py',reason:'Too large'}],limitations:['Heuristic']};
const oldFetch=window.fetch;
window.fetch=async(url,options={})=>{
 qaRequests.push(url);
 if(url.startsWith('/api/scans?')){
  if(historyMode==='pending')return await new Promise(resolve=>qaHistoryResolve=resolve);
  if(historyMode==='error')return {ok:false,status:503,json:async()=>({detail:'History unavailable'})};
  const offset=Number(new URL(url,'http://local').searchParams.get('offset'));
  return {ok:true,json:async()=>({total:historyMode==='empty'?0:21,limit:20,offset,scans:historyMode==='empty'?[]:Array.from({length:offset?1:20},(_,i)=>({scan_id:offset+i+1,project_name:i===0&&!offset?'<img src=x onerror="window.qaInjected=true">':'project-'+(offset+i+1),project_path:'C:/fixture',completed_at:qaSnapshot.completed_at,summary:qaSnapshot.summary,partial:i===0}))})};
 }
 if(url.includes('/report?'))return qaReportError?{ok:false,status:404,json:async()=>({detail:'Scan not found.'})}:{ok:true,blob:async()=>new Blob([url.includes('format=pdf')?'%PDF-1.4\n%%EOF\n':'report'],{type:url.includes('format=pdf')?'application/pdf':'text/plain'})};
 if(url.startsWith('/api/scans/')){
  if(qaDetailPending)return await new Promise(resolve=>qaDetailResolve=resolve);
  return qaOpenError?{ok:false,status:404,json:async()=>({detail:'Scan not found.'})}:{ok:true,json:async()=>structuredClone(qaSnapshot)};
 }
 if(url==='/api/analyze')return {ok:true,json:async()=>({...structuredClone(qaSnapshot),scan_id:22})};
 return oldFetch(url,options);
};
URL.createObjectURL=()=> 'blob:qa-test';URL.revokeObjectURL=()=>{};
const anchorClick=HTMLAnchorElement.prototype.click;
HTMLAnchorElement.prototype.click=function(){if(this.download){qaDownloads.push({name:this.download,href:this.href});}else{anchorClick.call(this);}};
</script>"""
HISTORY_QA = r"""(async()=>{
const checks=[];function check(v,n){if(!v)throw Error(n);checks.push(n);}const tick=()=>new Promise(r=>setTimeout(r,20));
await loadModels();await loadHistory(0);
check(document.querySelectorAll('#history-body tr').length===20,'real history page rendered');
check(document.querySelector('#history-body').textContent.includes('<img src=x'),'project text preserved safely');
check(!document.querySelector('#history-body img')&&!window.qaInjected,'history text not interpreted as HTML');
check(document.querySelector('#history-body').textContent.includes('Partial')&&document.querySelector('#history-body').textContent.includes('Complete'),'coverage labels');
check(document.querySelector('#history-previous').disabled&&!document.querySelector('#history-next').disabled,'first page controls');
document.querySelector('#history-next').click();await tick();
check(historyOffset===20&&document.querySelector('#history-range').textContent==='21-21 of 21 scans','next page');
check(document.querySelector('#history-next').disabled&&!document.querySelector('#history-previous').disabled,'last page controls');
document.querySelector('#history-previous').click();await tick();
const before=qaRequests.length;document.querySelector('#history-body button').click();await tick();
check(document.querySelector('#results-description').textContent.startsWith('Previous scan #1')&&document.querySelector('#results-description').textContent.includes(formatScanTime(qaSnapshot.completed_at)),'saved scan label and original time');
check(activeScanId===1&&!document.querySelector('#report-controls').hidden,'saved download controls enabled');
check(qaRequests.slice(before).every(u=>u==='/api/scans/1'),'open makes only saved-snapshot request, no scan or AI calls');
check(!document.querySelector('#findings-body img')&&document.querySelector('#findings-body').textContent.includes('<script>untrusted'),'finding text escaped');
check(modelSelect.value==='test:one'&&!document.querySelector('.ai-action').disabled,'model selection and Suggest a fix preserved');
for(const format of ['json','csv','pdf'])await downloadReport(1,format);
check(qaDownloads.map(d=>d.name).join(',')==='codepulse-scan-1.json,codepulse-scan-1.csv,codepulse-scan-1.pdf','all download actions');
check(document.querySelector('#report-status').textContent.includes('download requested'),'download success status');
qaReportError=true;await downloadReport(1,'pdf');check(document.querySelector('#report-status').textContent.includes('Scan not found.'),'download error status');qaReportError=false;
const downloadFetch=window.fetch;let resolvePDF;let pdfRequests=0;
window.fetch=async(url,options)=>url.endsWith('format=pdf')?(pdfRequests++,await new Promise(resolve=>resolvePDF=resolve)):downloadFetch(url,options);
const firstPDF=downloadReport(1,'pdf');await tick();await downloadReport(1,'pdf');
check(pdfRequests===1&&document.querySelector('#download-pdf').disabled,'duplicate PDF clicks blocked');
check(document.querySelector('#report-status').textContent.includes('Preparing PDF'),'PDF loading feedback');
resolvePDF({ok:true,blob:async()=>new Blob(['%PDF-1.4\n%%EOF\n'],{type:'application/pdf'})});await firstPDF;window.fetch=downloadFetch;
check(!document.querySelector('#download-pdf').disabled,'PDF controls recover');
const pdfButtonCount=qaDownloads.length;document.querySelector('#download-pdf').click();for(let i=0;i<100&&qaDownloads.length===pdfButtonCount;i++)await tick();check(qaDownloads.length===pdfButtonCount+1&&qaDownloads.at(-1).name==='codepulse-scan-1.pdf','PDF button connected');
historyMode='empty';await loadHistory(0);check(document.querySelector('#history-body').textContent.includes('No saved scans yet')&&document.querySelector('#history-range').textContent==='0 saved scans','honest empty state');
historyMode='error';await loadHistory(0);check(document.querySelector('#history-message').textContent.includes('History unavailable')&&!document.querySelector('#refresh-history').disabled,'history error and retry');
historyMode='pending';const pending=loadHistory(0);await tick();check(document.querySelector('#history').getAttribute('aria-busy')==='true'&&document.querySelector('#history-next').disabled,'loading state');
qaHistoryResolve({ok:true,json:async()=>({scans:[],total:0,limit:20,offset:0})});await pending;check(!historyLoading,'loading state restored');
historyMode='data';await loadHistory(0);qaOpenError=true;await openScan(1);check(document.querySelector('#results-description').textContent.includes('Scan not found.')&&document.querySelector('#report-controls').hidden,'open error clears old results');qaOpenError=false;
qaDetailPending=true;const opening=openScan(1);await tick();document.querySelector('#project-path').value='fixture';form.dispatchEvent(new Event('submit',{cancelable:true}));await tick();
qaDetailResolve({ok:true,json:async()=>structuredClone(qaSnapshot)});await opening;qaDetailPending=false;
check(activeScanId===22&&document.querySelector('#results-description').textContent.startsWith('Latest scan'),'stale history response cannot replace fresh scan');
check(message.textContent.startsWith('Analysis finished:'),'fresh analysis success message');
await openScan(1);
const nativeFetch=window.fetch;window.fetch=async(url,options)=>url==='/api/analyze'?{ok:true,json:async()=>({...structuredClone(qaSnapshot),scan_id:null})}:nativeFetch(url,options);
form.dispatchEvent(new Event('submit',{cancelable:true}));await tick();check(document.querySelector('#report-controls').hidden&&document.querySelector('#report-status').textContent.includes('not saved'),'unsaved scan cannot download');window.fetch=nativeFetch;
await openScan(1);const card=document.querySelector('#history').getBoundingClientRect();check(card.right<=innerWidth+1,'history card fits viewport');
check(qaErrors.length===0,'no JavaScript syntax or runtime errors');
const out=document.createElement('pre');out.id='qa-result';out.textContent=JSON.stringify({passed:true,checks});document.body.replaceChildren(out);
})().catch(e=>{const out=document.createElement('pre');out.id='qa-result';out.textContent=JSON.stringify({passed:false,error:String(e),errors:qaErrors});document.body.replaceChildren(out);});"""


RISK_JSON = '{"version": "heuristic-v1", "disclaimer": "Heuristic triage estimate, not a failure probability or proof of software safety.", "findings": [{"finding_index": 0, "score": 30, "level": "Medium", "explanation": "Possible unused import: review intentional exports and side effects. Severity, certainty, and category are not added together.", "factor": "rule_category", "insufficient_evidence": false}], "summary": {"total_findings": 1, "counts_by_level": {"Low": 0, "Medium": 1, "High": 0, "Critical": 0}, "score": 30, "level": "Medium", "explanation": "Maximum finding score; findings are not summed, so duplicate findings cannot inflate this score. Counts describe reported finding instances. Coverage is partial; unscanned files are not assessed.", "insufficient_evidence_count": 0, "main_contributors": [{"finding_index": 0, "rule": "unused_import", "score": 30, "explanation": "Possible unused import: review intentional exports and side effects. Severity, certainty, and category are not added together."}]}}'
EVALUATION_JSON = '{"dataset_version": "synthetic-v1", "dataset_sha256": "0af55720b89c2743e19d97dcb9d2b1172f2755963a197444d661285ac433557a", "sample_size": 18, "rules": ["syntax_error", "unused_import", "todo", "fixme", "bare_except"], "classification_units": 90, "classification": {"tp": 8, "fp": 1, "fn": 1, "tn": 80, "precision": 0.8888888888888888, "recall": 0.8888888888888888, "f1": 0.8888888888888888}, "exact_location": {"tp": 8, "fp": 1, "fn": 1, "tn": null, "precision": 0.8888888888888888, "recall": 0.8888888888888888, "f1": 0.8888888888888888}, "duplicates_ignored": 0, "matching": "Classification unit: fixture/rule pair. Exact location: rule plus 1-based line within each fixture; duplicates count once. Exact-location TN is undefined.", "limitation": "Measured only on included synthetic fixtures, including known heuristic limitations. Markers are not necessarily runtime defects. No training or generalization claim."}'
RISK_SETUP = HISTORY_SETUP + '<script>qaSnapshot.risk = ' + RISK_JSON + ';window.qaEvaluation = ' + EVALUATION_JSON + ';qaSnapshot.risk.findings[0].explanation=\'<img src=x onerror="window.qaInjected=true">\';\nwindow.qaEvalMode=\'success\';window.qaEvalRequests=0;window.qaEvalResolve=null;\nconst historyFetch=window.fetch;\nwindow.fetch=async(url,options)=>{\n if(url===\'/api/evaluation\'){\n  qaEvalRequests++;\n  if(qaEvalMode===\'pending\')return await new Promise(resolve=>qaEvalResolve=resolve);\n  if(qaEvalMode===\'error\')return {ok:false,status:503,json:async()=>({detail:\'Fixture evaluation unavailable\'})};\n  const data=structuredClone(qaEvaluation);\n  if(qaEvalMode===\'zero\')for(const key of [\'classification\',\'exact_location\'])Object.assign(data[key],{tp:0,fp:0,fn:0,precision:null,recall:null,f1:null});\n  return {ok:true,json:async()=>data};\n }\n return historyFetch(url,options);\n};</script>'
RISK_QA = "(async()=>{\nconst checks=[];function check(v,n){if(!v)throw Error(n);checks.push(n);}const tick=()=>new Promise(r=>setTimeout(r,20));\nawait loadModels();await loadHistory(0);await openScan(1);\ncheck(!document.querySelector('#risk-summary').hidden,'project risk visible');\ncheck(document.querySelector('#risk-summary').textContent.includes('30 / 100 - Medium'),'finding score aggregated');\ncheck(document.querySelector('#risk-summary').textContent.includes('not a failure probability'),'risk disclaimer visible');\ncheck(document.querySelector('#risk-summary').textContent.includes('Coverage is partial'),'coverage caveat visible');\ncheck(document.querySelector('#findings-body').textContent.includes('30 / 100 - Medium'),'finding risk displayed');\ncheck(!document.querySelector('#findings-body img')&&!window.qaInjected,'risk explanations escaped');\ncheck(qaEvalRequests===0,'evaluation is not automatic');\ndocument.querySelector('#run-evaluation').click();await tick();\ncheck(!document.querySelector('#evaluation-results').hidden,'evaluation visible');\ncheck(document.querySelector('#evaluation-results').textContent.includes('18 synthetic fixtures'),'fixture size displayed');\ncheck(document.querySelector('#evaluation-results').textContent.includes('TP: 8 / FP: 1 / FN: 1 / TN: 80'),'confusion counts displayed');\ncheck(document.querySelector('#evaluation-results').textContent.includes('Precision: 0.889'),'measured precision displayed');\ncheck(document.querySelector('#evaluation-results').textContent.includes('TN: Unavailable'),'undefined location TN labelled');\nqaEvalMode='zero';await loadEvaluation();check(document.querySelector('#evaluation-results').textContent.includes('Precision: Unavailable'),'undefined precision not invented');\nqaEvalMode='error';await loadEvaluation();check(document.querySelector('#evaluation-status').textContent.includes('Fixture evaluation unavailable')&&document.querySelector('#evaluation-results').hidden,'evaluation error state');\nqaEvalMode='pending';const pending=loadEvaluation();await tick();const requests=qaEvalRequests;await loadEvaluation();\ncheck(document.querySelector('#run-evaluation').disabled&&qaEvalRequests===requests,'loading and duplicate protection');\ncheck(document.querySelector('#evaluation-status').textContent.includes('Evaluating included fixtures'),'loading message');\nqaEvalResolve({ok:true,json:async()=>structuredClone(qaEvaluation)});await pending;\ncheck(!document.querySelector('#run-evaluation').disabled,'evaluation action restored');\ncheck(!qaRequests.some(url=>url==='/api/ollama/suggest'||url==='/api/analyze'),'risk and evaluation do not trigger user scan or AI');\ncheck(document.querySelector('#evaluation').getBoundingClientRect().right<=innerWidth+1,'evaluation fits viewport');\ncheck(qaErrors.length===0,'no JS errors');\nconst out=document.createElement('pre');out.id='qa-result';out.textContent=JSON.stringify({passed:true,checks});document.body.replaceChildren(out);\n})().catch(e=>{const out=document.createElement('pre');out.id='qa-result';out.textContent=JSON.stringify({passed:false,error:String(e),errors:qaErrors});document.body.replaceChildren(out);});"


VALIDATION_JSON = '{"dataset_version": "synthetic-v2", "dataset_sha256": "61c2ef6a45a3a923324dae63a40ffebac83d99fcb9eefe4086acd4a29f13e9ff", "sample_size": 40, "positive_fixtures": 20, "negative_fixtures": 20, "rules": ["syntax_error", "unused_import", "todo", "fixme", "bare_except"], "classification_units": 200, "classification": {"tp": 19, "fp": 3, "fn": 2, "tn": 176, "precision": 0.8636363636363636, "recall": 0.9047619047619048, "f1": 0.8837209302325582}, "exact_location": {"tp": 19, "fp": 3, "fn": 2, "tn": null, "precision": 0.8636363636363636, "recall": 0.9047619047619048, "f1": 0.8837209302325582}, "per_rule": {"syntax_error": {"classification": {"tp": 4, "fp": 0, "fn": 0, "tn": 36, "precision": 1.0, "recall": 1.0, "f1": 1.0}, "exact_location": {"tp": 4, "fp": 0, "fn": 0, "tn": null, "precision": 1.0, "recall": 1.0, "f1": 1.0}}, "unused_import": {"classification": {"tp": 7, "fp": 3, "fn": 2, "tn": 28, "precision": 0.7, "recall": 0.7777777777777778, "f1": 0.7368421052631579}, "exact_location": {"tp": 7, "fp": 3, "fn": 2, "tn": null, "precision": 0.7, "recall": 0.7777777777777778, "f1": 0.7368421052631579}}, "todo": {"classification": {"tp": 3, "fp": 0, "fn": 0, "tn": 37, "precision": 1.0, "recall": 1.0, "f1": 1.0}, "exact_location": {"tp": 3, "fp": 0, "fn": 0, "tn": null, "precision": 1.0, "recall": 1.0, "f1": 1.0}}, "fixme": {"classification": {"tp": 3, "fp": 0, "fn": 0, "tn": 37, "precision": 1.0, "recall": 1.0, "f1": 1.0}, "exact_location": {"tp": 3, "fp": 0, "fn": 0, "tn": null, "precision": 1.0, "recall": 1.0, "f1": 1.0}}, "bare_except": {"classification": {"tp": 2, "fp": 0, "fn": 0, "tn": 38, "precision": 1.0, "recall": 1.0, "f1": 1.0}, "exact_location": {"tp": 2, "fp": 0, "fn": 0, "tn": null, "precision": 1.0, "recall": 1.0, "f1": 1.0}}}, "errors": {"false_positives": [{"case": "dynamic_known_limit", "issue_type": "unused_import", "line": 1, "label_reason": "globals()[\\"os\\"] intentionally uses the imported module. The name has no ordinary AST Name load; dynamic access is a documented ambiguity. No unused-import positive is assigned under the stated labeling policy."}, {"case": "nested_global_use", "issue_type": "unused_import", "line": 1, "label_reason": "A deeply nested function references the module import. No unused-import positive is assigned under the stated labeling policy."}, {"case": "dynamic_math_regression", "issue_type": "unused_import", "line": 1, "label_reason": "Dynamic dictionary access intentionally uses math; a regression negative for the known false positive. No unused-import positive is assigned under the stated labeling policy."}], "false_negatives": [{"case": "rebinding_known_limit", "issue_type": "unused_import", "line": 1, "label_reason": "The os import is overwritten before its only name use. The imported binding is unused; symbol-table name matching misses this."}, {"case": "alias_rebinding_regression", "issue_type": "unused_import", "line": 1, "label_reason": "The alias is overwritten before use; this is a rebinding regression positive."}]}, "duplicates_ignored": 0, "comparison": {"historical_baseline_available": false, "reference_name": "filewide-reference-v1", "explanation": "No versioned historical baseline is available. Reference is an independently implemented, file-wide Name/string-substring rule set, not a claimed historical release. Both systems use identical labels and fixtures.", "systems": {"current": {"classification": {"tp": 19, "fp": 3, "fn": 2, "tn": 176, "precision": 0.8636363636363636, "recall": 0.9047619047619048, "f1": 0.8837209302325582}, "exact_location": {"tp": 19, "fp": 3, "fn": 2, "tn": null, "precision": 0.8636363636363636, "recall": 0.9047619047619048, "f1": 0.8837209302325582}, "per_rule": {"syntax_error": {"classification": {"tp": 4, "fp": 0, "fn": 0, "tn": 36, "precision": 1.0, "recall": 1.0, "f1": 1.0}, "exact_location": {"tp": 4, "fp": 0, "fn": 0, "tn": null, "precision": 1.0, "recall": 1.0, "f1": 1.0}}, "unused_import": {"classification": {"tp": 7, "fp": 3, "fn": 2, "tn": 28, "precision": 0.7, "recall": 0.7777777777777778, "f1": 0.7368421052631579}, "exact_location": {"tp": 7, "fp": 3, "fn": 2, "tn": null, "precision": 0.7, "recall": 0.7777777777777778, "f1": 0.7368421052631579}}, "todo": {"classification": {"tp": 3, "fp": 0, "fn": 0, "tn": 37, "precision": 1.0, "recall": 1.0, "f1": 1.0}, "exact_location": {"tp": 3, "fp": 0, "fn": 0, "tn": null, "precision": 1.0, "recall": 1.0, "f1": 1.0}}, "fixme": {"classification": {"tp": 3, "fp": 0, "fn": 0, "tn": 37, "precision": 1.0, "recall": 1.0, "f1": 1.0}, "exact_location": {"tp": 3, "fp": 0, "fn": 0, "tn": null, "precision": 1.0, "recall": 1.0, "f1": 1.0}}, "bare_except": {"classification": {"tp": 2, "fp": 0, "fn": 0, "tn": 38, "precision": 1.0, "recall": 1.0, "f1": 1.0}, "exact_location": {"tp": 2, "fp": 0, "fn": 0, "tn": null, "precision": 1.0, "recall": 1.0, "f1": 1.0}}}, "errors": {"false_positives": [{"case": "dynamic_known_limit", "issue_type": "unused_import", "line": 1, "label_reason": "globals()[\\"os\\"] intentionally uses the imported module. The name has no ordinary AST Name load; dynamic access is a documented ambiguity. No unused-import positive is assigned under the stated labeling policy."}, {"case": "nested_global_use", "issue_type": "unused_import", "line": 1, "label_reason": "A deeply nested function references the module import. No unused-import positive is assigned under the stated labeling policy."}, {"case": "dynamic_math_regression", "issue_type": "unused_import", "line": 1, "label_reason": "Dynamic dictionary access intentionally uses math; a regression negative for the known false positive. No unused-import positive is assigned under the stated labeling policy."}], "false_negatives": [{"case": "rebinding_known_limit", "issue_type": "unused_import", "line": 1, "label_reason": "The os import is overwritten before its only name use. The imported binding is unused; symbol-table name matching misses this."}, {"case": "alias_rebinding_regression", "issue_type": "unused_import", "line": 1, "label_reason": "The alias is overwritten before use; this is a rebinding regression positive."}]}, "duplicates_ignored": 0}, "reference": {"classification": {"tp": 16, "fp": 0, "fn": 5, "tn": 179, "precision": 1.0, "recall": 0.7619047619047619, "f1": 0.8648648648648649}, "exact_location": {"tp": 16, "fp": 0, "fn": 5, "tn": null, "precision": 1.0, "recall": 0.7619047619047619, "f1": 0.8648648648648649}, "per_rule": {"syntax_error": {"classification": {"tp": 4, "fp": 0, "fn": 0, "tn": 36, "precision": 1.0, "recall": 1.0, "f1": 1.0}, "exact_location": {"tp": 4, "fp": 0, "fn": 0, "tn": null, "precision": 1.0, "recall": 1.0, "f1": 1.0}}, "unused_import": {"classification": {"tp": 4, "fp": 0, "fn": 5, "tn": 31, "precision": 1.0, "recall": 0.4444444444444444, "f1": 0.6153846153846154}, "exact_location": {"tp": 4, "fp": 0, "fn": 5, "tn": null, "precision": 1.0, "recall": 0.4444444444444444, "f1": 0.6153846153846154}}, "todo": {"classification": {"tp": 3, "fp": 0, "fn": 0, "tn": 37, "precision": 1.0, "recall": 1.0, "f1": 1.0}, "exact_location": {"tp": 3, "fp": 0, "fn": 0, "tn": null, "precision": 1.0, "recall": 1.0, "f1": 1.0}}, "fixme": {"classification": {"tp": 3, "fp": 0, "fn": 0, "tn": 37, "precision": 1.0, "recall": 1.0, "f1": 1.0}, "exact_location": {"tp": 3, "fp": 0, "fn": 0, "tn": null, "precision": 1.0, "recall": 1.0, "f1": 1.0}}, "bare_except": {"classification": {"tp": 2, "fp": 0, "fn": 0, "tn": 38, "precision": 1.0, "recall": 1.0, "f1": 1.0}, "exact_location": {"tp": 2, "fp": 0, "fn": 0, "tn": null, "precision": 1.0, "recall": 1.0, "f1": 1.0}}}, "errors": {"false_positives": [], "false_negatives": [{"case": "unused_sibling", "issue_type": "unused_import", "line": 2, "label_reason": "The import in f is unused; an independent import in g is used."}, {"case": "unused_shadowing", "issue_type": "unused_import", "line": 1, "label_reason": "The function parameter shadows the unused module import."}, {"case": "rebinding_known_limit", "issue_type": "unused_import", "line": 1, "label_reason": "The os import is overwritten before its only name use. The imported binding is unused; symbol-table name matching misses this."}, {"case": "incidental_string", "issue_type": "unused_import", "line": 1, "label_reason": "The substring os in most is unrelated to the unused os binding."}, {"case": "alias_rebinding_regression", "issue_type": "unused_import", "line": 1, "label_reason": "The alias is overwritten before use; this is a rebinding regression positive."}]}, "duplicates_ignored": 0}}}, "timing": {"repeats": 3, "warmups_per_fixture_system": 1, "protocol": "perf_counter seconds; temporary fixture setup and manifest loading excluded; each system includes source read, parse and rules; alternating measured order. Tiny-file microbenchmark, not throughput/general performance evidence.", "systems": {"current": {"seconds": [0.06340360000285727, 0.06335650000073656, 0.06337909999911062], "mean_seconds": 0.06337973333423481, "min_seconds": 0.06335650000073656, "max_seconds": 0.06340360000285727}, "reference": {"seconds": [0.024556800000937073, 0.02391019999868149, 0.02571010000156093], "mean_seconds": 0.024725700000393164, "min_seconds": 0.02391019999868149, "max_seconds": 0.02571010000156093}}}, "environment": {"python": "3.13.7", "platform": "Windows"}, "detector_sha256": "7883b82dff404827ae3b3850fcc85773f81cdd89ae1ef4a56d59a3d7c4c2ae9e", "reference_sha256": "3331a6c5b05913e5b87d21588cb57cd35d4759050b895b8b982afb1c137d9b8b", "matching": "Classification unit: fixture/rule pair. Exact location: rule plus 1-based line within each fixture; duplicates count once. Exact-location TN is undefined.", "limitation": "Measured only on curated synthetic fixtures, not a held-out real-world set. Borderline labels follow explicit policies; markers are not necessarily runtime defects. No training, automatic repair, calibrated risk or generalization claim."}'
VALIDATION_SETUP = RISK_SETUP.replace(EVALUATION_JSON, VALIDATION_JSON)
VALIDATION_QA = RISK_QA.replace("18 synthetic fixtures", "40 synthetic fixtures").replace("TP: 8 / FP: 1 / FN: 1 / TN: 80", "TP: 19 / FP: 3 / FN: 2 / TN: 176").replace("Precision: 0.889", "Precision: 0.864")
VALIDATION_QA = VALIDATION_QA.replace("qaEvalMode='zero';", "check(document.querySelector('#evaluation-results').textContent.includes('file-wide'),'reference explicitly documented');check(document.querySelector('#evaluation-results').textContent.includes('Per-rule results'),'per-rule detail available');check(document.querySelector('#evaluation-results').textContent.includes('reference / unused_import / exact rule-line'),'reference per-rule localization shown');check(document.querySelector('#evaluation-results').textContent.includes('Measured fixture runtime'),'runtime shown');check(document.querySelector('#evaluation-results').textContent.includes('nested_global_use'),'known errors visible');" + "qaEvalMode='zero';")

@unittest.skipUnless(CHROME.is_file(), "Installed Chrome unavailable; no browser installed by tests")
class DashboardTests(unittest.TestCase):
    def run_browser(self, setup=SETUP, qa=QA, width=1280):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == '/':
                    text = (ROOT/'frontend/index.html').read_text(encoding='utf-8-sig')
                    text = text.replace('<head>', '<head>'+setup).replace('</head>', '<script src="/qa.js" defer></script></head>')
                    content, mime = text.encode(), 'text/html'
                elif self.path == '/qa.js':
                    content, mime = qa.encode(), 'application/javascript'
                elif self.path in ['/static/js/auth.js','/static/js/dashboard.js','/static/css/dashboard.css']:
                    content = (ROOT/'frontend'/self.path.lstrip('/')).read_bytes()
                    mime = 'text/css' if self.path.endswith('.css') else 'application/javascript'
                else:
                    self.send_error(404); return
                self.send_response(200); self.send_header('Content-Type', mime+'; charset=utf-8'); self.end_headers(); self.wfile.write(content)
            def log_message(self,*args): pass
        server = ThreadingHTTPServer(('127.0.0.1',0), Handler)
        thread = threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        try:
            with disposable_profile() as profile:
                completed = run_chrome([str(CHROME), "--disable-background-networking", "--disable-component-update", "--disable-sync", "--disable-extensions", "--disable-default-apps", "--metrics-recording-only", "--no-proxy-server", '--headless=new','--disable-gpu','--no-first-run','--no-default-browser-check',f'--user-data-dir={profile}',f'--window-size={width},900','--virtual-time-budget=8000','--dump-dom',f'http://127.0.0.1:{server.server_port}/'],capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=45)
                match = re.search(r'<pre id="qa-result">(.*?)</pre>',completed.stdout,re.S)
                self.assertIsNotNone(match, completed.stderr[-1000:])
                result = json.loads(html.unescape(match.group(1)))
                self.assertTrue(result['passed'],result)
        finally:
            server.shutdown();server.server_close();thread.join(timeout=5)


    def test_status_and_request_state_in_browser(self):
        self.run_browser()


    def test_history_reports_desktop(self):
        self.run_browser(setup=HISTORY_SETUP, qa=HISTORY_QA)

    def test_history_reports_mobile(self):
        self.run_browser(setup=HISTORY_SETUP, qa=HISTORY_QA, width=390)


    def test_risk_and_evaluation_desktop(self):
        self.run_browser(setup=RISK_SETUP, qa=RISK_QA)

    def test_risk_and_evaluation_mobile(self):
        self.run_browser(setup=RISK_SETUP, qa=RISK_QA, width=390)


    def test_validation_comparison_desktop(self):
        self.run_browser(setup=VALIDATION_SETUP, qa=VALIDATION_QA)

    def test_validation_comparison_mobile(self):
        self.run_browser(setup=VALIDATION_SETUP, qa=VALIDATION_QA, width=390)


    def test_suggestion_excerpt_limits_and_error_feedback(self):
        setup = SETUP + r"""<script>
window.qaPayloads=[];window.qaSuggestionFailure=false;
const previousFetch=window.fetch;
window.fetch=async(url,options={})=>{
 if(url==='/api/ollama/suggest'){
  qaPayloads.push(JSON.parse(options.body));
  if(qaSuggestionFailure)return {ok:false,status:422,json:async()=>({detail:[{msg:'too long'}]})};
  return {ok:true,json:async()=>({model:'test:one',explanation:'Mocked explanation',suggested_fix:'Review',example_code:'# illustrative',verification:'Review manually',disclaimer:'Not verified'})};
 }
 return previousFetch(url,options);
};
</script>"""
        qa = r"""addEventListener('load',async()=>{try{
 const assert=(ok,message)=>{if(!ok)throw Error(message)};
 for(let i=0;i<100&&!modelSelect.value;i++)await new Promise(r=>setTimeout(r,10));
 const ordinary={file:'example.py',line:1,severity:'info',issue_type:'todo',certainty:'observation',explanation:'TODO review'};
 await getSuggestion(ordinary);
 assert(JSON.stringify(qaPayloads[0].finding)===JSON.stringify(ordinary),'Ordinary finding changed');
 for(const explanation of ['TODO '+ 'details '.repeat(800),'FIXME '+String.fromCodePoint(0x1f680).repeat(3500)]){
  const finding={...ordinary,explanation};const original=JSON.stringify(finding);
  await getSuggestion(finding);
  const sent=qaPayloads.at(-1).finding;
  assert(Array.from(sent.explanation).length<=3000,'API character limit exceeded');
  assert(sent.explanation.includes('[TRUNCATED EXCERPT:'),'Truncation not disclosed to model');
  assert(sent.explanation.includes('Do not assume omitted context.'),'Missing context caveat');
  assert(document.querySelector('#ai-content').textContent.includes('Explanation shortened'),'User notice missing');
  assert(JSON.stringify(finding)===original,'Original finding mutated');
 }
 assert(prepareSuggestionFinding({...ordinary,explanation:'x'.repeat(3000)}).notice==='','Boundary truncated unnecessarily');
 const calls=qaPayloads.length;
 await getSuggestion({...ordinary,file:'x'.repeat(1025)});
 assert(qaPayloads.length===calls,'Oversized path sent');
 assert(document.querySelector('#ai-status').textContent.includes('full finding remains'),'Rejection unclear');
 qaSuggestionFailure=true;
 await getSuggestion(ordinary);
 assert(document.querySelector('#ai-status').textContent.includes('input limits'),'422 feedback unclear');
 assert(!aiBusy,'Request state stuck');
 assert(qaErrors.length===0,'Browser errors');
 const out=document.createElement('pre');out.id='qa-result';out.textContent=JSON.stringify({passed:true});document.body.append(out);
 }catch(e){const out=document.createElement('pre');out.id='qa-result';out.textContent=JSON.stringify({passed:false,error:String(e),errors:qaErrors});document.body.append(out);}});"""
        self.run_browser(setup=setup, qa=qa)


    def run_combined_pdf_flow(self, width):
        import hashlib
        finding = dict(file="synthetic.py",line=4,severity="info",issue_type="todo",certainty="observation",explanation="TODO review caf"+chr(233)+" "+chr(0x1f680))
        expected = hashlib.sha256(json.dumps(dict(scan_id=1,position=0,finding=finding),sort_keys=True,ensure_ascii=False,separators=(",",":")).encode()).hexdigest()
        setup = HISTORY_SETUP + "<script>window.qaSavedFinding=" + json.dumps(finding) + ";window.qaExpectedFingerprint=" + json.dumps(expected) + r""";
qaSnapshot.findings=[qaSavedFinding];window.qaSavedCalls=0;window.qaSaveMode='success';window.qaSavedPayload=null;window.qaCSRF=null;
const beforeSavedFetch=window.fetch;
window.fetch=async(url,options={})=>{
 if(url==='/api/scans/1/findings/0/suggest'){
  qaSavedCalls++;qaRequests.push(url);qaSavedPayload=JSON.parse(options.body);qaCSRF=options.headers.get('X-CSRF-Token');
  if(qaSaveMode==='failed')return {ok:false,status:503,json:async()=>({detail:'Ollama timed out.'})};
  return {ok:true,json:async()=>({model:'test:one',explanation:'Illustrative saved advice',suggested_fix:'Review this task',example_code:'pass',verification:'Review manually',disclaimer:'Unverified advice',scan_id:1,finding_position:0,finding_fingerprint:qaSavedPayload.finding_fingerprint,saved:qaSaveMode==='success',generated_at:'2026-01-02T03:04:05+00:00',warning:qaSaveMode==='unsaved'?'AI advice could not be saved; it will not appear in Combined PDF.':null})};
 }
 return beforeSavedFetch(url,options);
};</script>"""
        qa = r"""(async()=>{
 const check=(value,label)=>{if(!value)throw Error(label)};
 const wait=async(predicate)=>{for(let i=0;i<150;i++){if(predicate())return;await new Promise(r=>setTimeout(r,20))}throw Error('Timed out waiting for UI')};
 await loadModels();await openScan(1);
 check(qaSavedCalls===0,'Opening history generated advice');
 check(document.querySelector('#download-pdf').textContent==='Static Analysis PDF','Static PDF label unclear');
 document.querySelector('.ai-action').click();await wait(()=>qaSavedCalls===1&&!aiBusy);
 check(qaSavedPayload.finding_fingerprint===qaExpectedFingerprint,'Unicode fingerprint mismatch');
 check(Object.keys(qaSavedPayload).sort().join(',')==='finding_fingerprint,model','Client submitted finding or AI response');
 check(qaCSRF==='mock-session-csrf-token','CSRF header missing');
 check(document.querySelector('#ai-content').textContent.includes('AI advice saved for scan #1'),'Saved notice missing');
 check(document.querySelector('#ai-content').textContent.includes('Unverified advice'),'Advisory label missing');
 document.querySelector('#download-combined-pdf').click();await wait(()=>!reportBusy&&qaDownloads.length===1);
 check(qaRequests.at(-1)==='/api/scans/1/report?format=pdf&include_ai=true','Wrong combined URL');
 check(qaDownloads[0].name==='codepulse-scan-1-combined.pdf','Wrong combined filename');
 document.querySelector('#download-pdf').click();await wait(()=>!reportBusy&&qaDownloads.length===2);
 check(qaDownloads[1].name==='codepulse-scan-1.pdf','Static PDF changed');
 qaReportError=true;await downloadReport(1,'pdf',true);
 check(document.querySelector('#report-status').textContent.includes('Scan not found.'),'Combined error hidden');qaReportError=false;
 check(qaSavedCalls===1,'Report download generated advice');
 qaSaveMode='unsaved';document.querySelector('.ai-action').click();await wait(()=>qaSavedCalls===2&&!aiBusy);
 check(document.querySelector('#ai-content').textContent.includes('could not be saved'),'Persistence failure hidden');
 qaSaveMode='failed';document.querySelector('.ai-action').click();await wait(()=>qaSavedCalls===3&&!aiBusy);
 check(document.querySelector('#ai-status').textContent.includes('timed out'),'Generation failure hidden');
 check(document.querySelector('#ai-content').textContent==='','Failed attempt presented as success');
 await openScan(1);check(qaSavedCalls===3,'Reopening history generated advice');
 check(document.querySelector('#report-controls').getBoundingClientRect().right<=innerWidth+1,'Report controls overflow');
 check(qaErrors.length===0,'JavaScript errors');
 const out=document.createElement('pre');out.id='qa-result';out.textContent=JSON.stringify({passed:true});document.body.append(out);
 })().catch(e=>{const out=document.createElement('pre');out.id='qa-result';out.textContent=JSON.stringify({passed:false,error:String(e),errors:qaErrors});document.body.append(out);});"""
        self.run_browser(setup=setup,qa=qa,width=width)

    def test_saved_advice_and_combined_pdf_desktop(self):
        self.run_combined_pdf_flow(1280)

    def test_saved_advice_and_combined_pdf_mobile(self):
        self.run_combined_pdf_flow(390)


    def test_combined_download_rejects_html_instead_of_pdf(self):
        setup = HISTORY_SETUP + r"""<script>
const validFetch=window.fetch;
window.fetch=async(url,options={})=>url.includes('/report?')?{ok:true,status:200,headers:new Headers({'Content-Type':'text/html'}),blob:async()=>new Blob(['<html>Sign in</html>'],{type:'text/html'})}:validFetch(url,options);
</script>"""
        qa = r"""(async()=>{
 const check=(value,label)=>{if(!value)throw Error(label)};
 await loadModels();await openScan(1);await downloadReport(1,'pdf',true);
 check(qaDownloads.length===0,'Non-PDF response was downloaded as a PDF');
 check(document.querySelector('#report-status').textContent.includes('PDF'),'Wrong-content error is unclear');
 check(!document.querySelector('#report-status').textContent.includes('download requested'),'False download success');
 const out=document.createElement('pre');out.id='qa-result';out.textContent=JSON.stringify({passed:true});document.body.append(out);
 })().catch(e=>{const out=document.createElement('pre');out.id='qa-result';out.textContent=JSON.stringify({passed:false,error:String(e)});document.body.append(out);});"""
        self.run_browser(setup=setup,qa=qa)


    def test_report_error_feedback_and_invalid_pdf_bodies(self):
        setup = HISTORY_SETUP + r"""<script>
window.qaReportMode='empty';const reportFetch=window.fetch;
window.fetch=async(url,options={})=>{
 if(!url.includes('/report?'))return reportFetch(url,options);
 if(qaReportMode==='forbidden')return {ok:false,status:403,json:async()=>({detail:'Session validation failed. Reload the page.'})};
 if(qaReportMode==='server')return {ok:false,status:502,json:async()=>{throw new SyntaxError('HTML error page')}};
 if(qaReportMode==='empty')return {ok:true,status:200,blob:async()=>new Blob([],{type:'application/pdf'})};
 if(qaReportMode==='invalid')return {ok:true,status:200,blob:async()=>new Blob(['not a PDF'],{type:'application/pdf'})};
 if(qaReportMode==='partial')return {ok:true,status:200,blob:async()=>new Blob(['%PDF-1.4\ntruncated'],{type:'application/pdf'})};
 if(qaReportMode==='redirect')return {ok:true,status:200,redirected:true,blob:async()=>new Blob(['%PDF-1.4\n%%EOF'],{type:'application/pdf'})};
 return reportFetch(url,options);
};</script>"""
        qa = r"""(async()=>{
 const check=(value,label)=>{if(!value)throw Error(label)};
 await loadModels();await openScan(1);
 for(const [mode,message] of [['forbidden','Session validation failed'],['server','HTTP 502'],['empty','empty report'],['invalid','invalid or incomplete'],['partial','invalid or incomplete'],['redirect','redirected']]){
  qaReportMode=mode;await downloadReport(1,'pdf',true);
  check(document.querySelector('#report-status').textContent.includes(message),'Unclear '+mode+' failure');
  check(!reportBusy&&!document.querySelector('#download-combined-pdf').disabled,'Download state stuck');
 }
 check(qaDownloads.length===0,'Invalid response downloaded');
 let expired='';try{await reportDownloadBlob({ok:false,status:401,json:async()=>({})},'pdf')}catch(error){expired=error.message}
 check(expired.includes('session expired'),'Missing authentication message');
 await downloadReport(null,'pdf',true);check(document.querySelector('#report-status').textContent.includes('Open a saved scan'),'Missing scan fails silently');
 check(qaErrors.length===0,'Browser errors');
 const out=document.createElement('pre');out.id='qa-result';out.textContent=JSON.stringify({passed:true});document.body.append(out);
 })().catch(e=>{const out=document.createElement('pre');out.id='qa-result';out.textContent=JSON.stringify({passed:false,error:String(e),errors:qaErrors});document.body.append(out);});"""
        self.run_browser(setup=setup,qa=qa)

    def run_copy_code_flow(self, width):
        setup = SETUP + r"""<script>
window.qaClipboard=[];window.qaClipboardMode='success';window.qaClipboardResolve=null;
Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText:async(text)=>{
 if(qaClipboardMode==='failure')throw new DOMException('Denied','NotAllowedError');
 qaClipboard.push(text);
 if(qaClipboardMode==='pending')await new Promise(resolve=>qaClipboardResolve=resolve);
}}});
</script>"""
        qa = r"""(async()=>{
 const check=(value,label)=>{if(!value)throw Error(label)};
 const tick=()=>new Promise(r=>setTimeout(r,20));
 const first="def first():\r\n    return '<tag>'\r\n";
 const second="\t# exact indentation\nprint('caf\u00e9')\n";
 document.querySelector('#ai-suggestion').hidden=false;
 const holder=document.querySelector('#ai-content');holder.replaceChildren(illustrativeCodeBlock(first),illustrativeCodeBlock(second));
 const blocks=holder.querySelectorAll('.illustrative-code');const a=blocks[0].querySelector('button');const b=blocks[1].querySelector('button');
 check(a.getAttribute('aria-label')==='Copy illustrative code','Accessible label missing');
 check(a.querySelector('svg')&&b.querySelector('svg'),'Copy icons missing');
 check(blocks[0].querySelector('code').textContent===first&&blocks[1].querySelector('code').textContent===second,'Displayed code changed');
 a.click();await tick();b.click();await tick();
 check(qaClipboard.length===2&&qaClipboard[0]===first&&qaClipboard[1]===second,'Wrong code or formatting copied');
 check(blocks[0].querySelector('.code-copy-feedback').textContent.includes('Copied!'),'Success feedback missing');
 check(!holder.querySelector('img'),'Code interpreted as markup');
 qaClipboardMode='pending';a.click();await tick();a.click();
 check(a.disabled&&!b.disabled,'Independent pending buttons not preserved');
 check(qaClipboard.length===3,'Duplicate copy not blocked');qaClipboardResolve();await tick();
 qaClipboardMode='failure';b.click();await tick();
 check(blocks[1].querySelector('.code-copy-feedback').textContent.includes('Copy failed'),'Clipboard denial hidden');
 check(b.querySelector('span').textContent==='Copy'&&!b.disabled,'Failure falsely claims copied or leaves disabled');
 check(blocks[0].querySelector('span').textContent==='Copied!','Other block feedback changed');
 Object.defineProperty(navigator,'clipboard',{configurable:true,value:undefined});b.click();await tick();
 check(blocks[1].querySelector('.code-copy-feedback').textContent.includes('copy it manually'),'Unsupported Clipboard API unclear');
 check(blocks[0].getBoundingClientRect().right<=innerWidth+1,'Code block overflows');
 for(let i=0;i<120&&a.querySelector('span').textContent!=='Copy';i++)await tick();
 check(a.querySelector('span').textContent==='Copy','Success feedback never resets');
 check(blocks[0].querySelector('code').textContent===first,'Copy changed the code');
 Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText:async(text)=>qaClipboard.push(text)}});
 const suggestionFetch=window.fetch;
 window.fetch=async(url,options={})=>url==='/api/ollama/suggest'?{ok:true,json:async()=>({model:'test:one',explanation:'Explanation outside code',suggested_fix:'Manual review only',example_code:first,verification:'Verification outside code',disclaimer:'Unverified illustrative advice'})}:suggestionFetch(url,options);
 await loadModels();await getSuggestion({file:'synthetic.py',line:1,severity:'info',issue_type:'todo',certainty:'observation',explanation:'TODO review'});
 const rendered=document.querySelector('#ai-content .code-copy');check(rendered,'Suggestion did not render copy control');
 rendered.click();await tick();check(qaClipboard.at(-1)===first,'Rendered suggestion copied surrounding text');
 check(document.querySelector('#ai-content').textContent.includes('Unverified illustrative advice'),'Disclaimer lost');
 check(qaErrors.length===0,'Browser errors');
 const out=document.createElement('pre');out.id='qa-result';out.textContent=JSON.stringify({passed:true});document.body.append(out);
 })().catch(e=>{const out=document.createElement('pre');out.id='qa-result';out.textContent=JSON.stringify({passed:false,error:String(e),errors:qaErrors});document.body.append(out);});"""
        self.run_browser(setup=setup,qa=qa,width=width)

    def test_copy_code_independent_blocks_desktop(self):
        self.run_copy_code_flow(1280)

    def test_copy_code_independent_blocks_narrow(self):
        self.run_copy_code_flow(390)


    def run_delete_history_flow(self, width):
        setup = HISTORY_SETUP + r"""<script>
window.qaDeleted=[];window.qaDeleteCalls=0;window.qaDeleteError=false;window.qaDeleteResolve=null;window.qaDeletePending=false;
const deletionFetch=window.fetch;
window.fetch=async(url,options={})=>{
 if(options.method==='DELETE'){
  qaDeleteCalls++;
  if(new Headers(options.headers).get('X-CSRF-Token')!=='mock-session-csrf-token')throw Error('Missing deletion CSRF');
  if(qaDeletePending)await new Promise(resolve=>qaDeleteResolve=resolve);
  if(qaDeleteError)return {ok:false,status:503,json:async()=>({detail:'Synthetic storage failure; no changes committed.'})};
  const all=url==='/api/scans';const body=JSON.parse(options.body);
  if(body.confirmation!==(all?'DELETE ALL HISTORY':'DELETE SCAN'))throw Error('Wrong confirmation');
  const count=all?21-qaDeleted.length:1;
  if(all)qaDeleted=Array.from({length:21},(_,i)=>i+1);else qaDeleted.push(Number(url.split('/').pop()));
  return {ok:true,json:async()=>({deleted_count:count})};
 }
 if(url.startsWith('/api/scans?')){
  const offset=Number(new URL(url,'http://local').searchParams.get('offset'));
  const entries=Array.from({length:21},(_,i)=>({scan_id:i+1,project_name:'synthetic-'+(i+1),project_path:'synthetic',completed_at:qaSnapshot.completed_at,summary:qaSnapshot.summary,partial:false})).filter(item=>!qaDeleted.includes(item.scan_id));
  return {ok:true,json:async()=>({scans:entries.slice(offset,offset+20),total:entries.length,limit:20,offset,totals:{saved_scans:entries.length,saved_findings:entries.length}})};
 }
 return deletionFetch(url,options);
};</script>"""
        qa = r"""(async()=>{
const check=(v,n)=>{if(!v)throw Error(n)};const tick=()=>new Promise(r=>setTimeout(r,20));
const wait=async(p)=>{for(let i=0;i<150;i++){if(p())return;await tick()}throw Error('Wait timeout')};
await loadHistory(0);await openScan(1);
const dialog=document.querySelector('#delete-history-dialog');
document.querySelector('.history-delete').click();check(dialog.open,'Delete confirmation absent');
check(dialog.textContent.includes('synthetic-1'),'Wrong project confirmation');
check(dialog.getBoundingClientRect().right<=innerWidth+1,'Dialog overflow');
document.querySelector('#cancel-history-delete').click();await tick();check(qaDeleteCalls===0,'Cancel deleted data');
qaDeleteError=true;requestHistoryDeletion({scan_id:1,project_name:'synthetic-1'});
document.querySelector('#confirm-history-delete').click();await wait(()=>!deleteBusy);
check(activeScanId===1&&!document.querySelector('#live-results').hidden,'Failed delete lost results');
check(document.querySelector('#deletion-message').textContent.includes('Synthetic storage failure'),'Failure hidden');
qaDeleteError=false;qaDeletePending=true;requestHistoryDeletion({scan_id:1,project_name:'synthetic-1'});
document.querySelector('#confirm-history-delete').click();await tick();const count=qaDeleteCalls;
document.querySelector('#delete-history-form').dispatchEvent(new Event('submit',{cancelable:true}));await tick();check(qaDeleteCalls===count,'Duplicate deletion');
qaDeleteResolve();qaDeletePending=false;await wait(()=>!deleteBusy&&historyTotal===20);
check(activeScanId===null&&document.querySelector('#live-results').hidden&&document.querySelector('#report-controls').hidden,'Deleted active scan remains');
check(document.querySelector('#saved-history-totals').textContent.includes('Saved findings: 20'),'Totals stale');
// A delayed saved-scan response must not revive a subsequently deleted result.
qaDetailPending=true;const pending=openScan(2);await tick();requestHistoryDeletion({scan_id:2,project_name:'synthetic-2'});document.querySelector('#confirm-history-delete').click();await wait(()=>!deleteBusy);
qaDetailResolve({ok:true,json:async()=>({...structuredClone(qaSnapshot),scan_id:2})});await pending;qaDetailPending=false;
check(activeScanId===null&&document.querySelector('#live-results').hidden,'Pending result restored deleted scan');
await openScan(3);requestHistoryDeletion({scan_id:4,project_name:'synthetic-4'});document.querySelector('#confirm-history-delete').click();await wait(()=>!deleteBusy);
check(activeScanId===1&&!document.querySelector('#live-results').hidden,'Unrelated result cleared');
requestHistoryDeletion();check(document.querySelector('#confirm-history-delete').disabled,'Clear all not gated');
document.querySelector('#delete-confirmation').value='wrong';document.querySelector('#delete-confirmation').dispatchEvent(new Event('input'));check(document.querySelector('#confirm-history-delete').disabled,'Wrong phrase accepted');
document.querySelector('#delete-confirmation').value='DELETE ALL HISTORY';document.querySelector('#delete-confirmation').dispatchEvent(new Event('input'));
document.querySelector('#confirm-history-delete').click();await wait(()=>!deleteBusy&&historyTotal===0);
check(historyOffset===0&&document.querySelector('#clear-history').disabled,'Empty pagination controls');
check(document.querySelector('#saved-history-totals').textContent.includes('Saved findings: 0'),'Empty totals');
check(document.querySelector('#live-results').hidden,'Clear all left results');
check(qaErrors.length===0,'Runtime errors: '+qaErrors.join(','));
const out=document.createElement('pre');out.id='qa-result';out.textContent=JSON.stringify({passed:true});document.body.append(out);
})().catch(e=>{const out=document.createElement('pre');out.id='qa-result';out.textContent=JSON.stringify({passed:false,error:String(e),errors:qaErrors});document.body.append(out);});"""
        self.run_browser(setup=setup, qa=qa, width=width)

    def test_delete_history_desktop(self):
        self.run_delete_history_flow(1280)

    def test_delete_history_mobile(self):
        self.run_delete_history_flow(390)
