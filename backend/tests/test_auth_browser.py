"""Live local login/logout UI test with temporary owner/history and mocked Ollama."""
import html
import json
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from browser_support import run_chrome
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import auth, main
from auth_support import TEST_PASSWORD
import uvicorn

ROOT = Path(__file__).resolve().parents[2]
CHROME = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")
QA = r"""
addEventListener('load',async()=>{
 const check=(value,label)=>{if(!value)throw Error(label)};
 const wait=async(predicate)=>{for(let i=0;i<500;i++){if(predicate())return;await new Promise(r=>setTimeout(r,20))}throw Error('UI wait timed out')};
 const report=(data)=>{const out=document.createElement('pre');out.id='auth-qa-result';out.textContent=JSON.stringify(data);document.body.append(out)};
 try{
  const stage=sessionStorage.getItem('auth-qa-stage')||'start';
  if(stage==='start'){
   await wait(()=>!document.querySelector('#login-submit').disabled);
   check(!document.querySelector('#login-form').checkValidity(),'Empty form accepted');
   const password=document.querySelector('#login-password');
   document.querySelector('#toggle-password').click();check(password.type==='text','Show password failed');
   document.querySelector('#toggle-password').click();check(password.type==='password','Hide password failed');
   document.querySelector('#login-identifier').value='fixture-owner';password.value='wrong password';
   document.querySelector('#login-form').requestSubmit();
   await wait(()=>document.querySelector('#login-message').textContent.includes('Invalid username/email'));
   check(password.value==='','Failed-login password retained');
   password.value=__PASSWORD__;
   sessionStorage.setItem('auth-qa-stage','dashboard');
   document.querySelector('#login-form').requestSubmit();
  }else if(stage==='dashboard'){
   check(location.pathname==='/','Valid login did not reach dashboard');
   await wait(()=>document.querySelector('#history-message').textContent.includes('No saved scans yet'));
   const response=await fetch('/api/scans');check(response.status===200,'History unavailable after login');
   check(!document.cookie.includes('codepulse_session'),'Session cookie visible to JavaScript');
   sessionStorage.setItem('auth-qa-stage','loggedout');
   document.querySelector('#logout-button').click();
  }else{
   check(location.pathname==='/login','Logout did not return to login');
   await wait(()=>!document.querySelector('#login-submit').disabled);
   check((await fetch('/api/scans')).status===401,'Logout did not protect history');
   check((await fetch('/health')).status===200,'Public health changed');
   check(document.documentElement.scrollWidth<=innerWidth,'Login page horizontal overflow');
   report({passed:true,width:innerWidth,checks:['required fields','password visibility','invalid credentials','valid login','authenticated dashboard/history','HttpOnly cookie','CSRF-protected logout','unauthenticated API after logout','login layout']});
  }
 }catch(error){report({passed:false,error:String(error),stage:sessionStorage.getItem('auth-qa-stage')})}
});
"""


@unittest.skipUnless(CHROME.is_file(), "Installed Chrome unavailable; no browser installed by tests")
class AuthBrowserTests(unittest.TestCase):
    def run_flow(self, width):
        with tempfile.TemporaryDirectory(prefix="codepulse-login-browser-") as temporary:
            root = Path(temporary)
            auth_db = root / "auth.sqlite3"
            auth.Store(auth_db).create_owner("fixture-owner", None, TEST_PASSWORD)
            script = QA.replace("__PASSWORD__", json.dumps(TEST_PASSWORD)).encode()
            async def wrapper(scope, receive, send):
                if scope.get("path") == "/__auth-qa.js":
                    await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"application/javascript")]})
                    await send({"type": "http.response.body", "body": script})
                    return
                if scope.get("path") not in {"/", "/login"}:
                    return await main.app(scope, receive, send)
                messages = []
                async def capture(message): messages.append(message)
                await main.app(scope, receive, capture)
                start = next(m for m in messages if m["type"] == "http.response.start")
                if start["status"] == 200:
                    body = b"".join(m.get("body", b"") for m in messages)
                    body = body.replace(b"</head>", b'<script src="/__auth-qa.js" defer></script></head>')
                    headers = [(key, value) for key, value in start["headers"] if key != b"content-length"]
                    headers.append((b"content-length", str(len(body)).encode()))
                    await send({**start, "headers": headers})
                    await send({"type": "http.response.body", "body": body})
                else:
                    for message in messages: await send(message)
            with patch.object(main.app.state, "auth_db_path", auth_db, create=True), patch.object(main.app.state, "history_db_path", root/"history.sqlite3", create=True), patch.object(main, "ollama_models", return_value=["fixture-local"]), patch.object(main, "inference_status", return_value={"state": "unverified", "tested_at": None, "error": None}), patch.object(main, "suggest", side_effect=AssertionError("No generation in login UI test")):
                sock = socket.socket()
                sock.bind(("127.0.0.1", 0))
                url = f"http://127.0.0.1:{sock.getsockname()[1]}/login"
                server = uvicorn.Server(uvicorn.Config(wrapper, log_level="critical", lifespan="off"))
                thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
                thread.start()
                try:
                    for _ in range(100):
                        if server.started: break
                        time.sleep(.02)
                    self.assertTrue(server.started)
                    completed = run_chrome([str(CHROME), "--disable-background-networking", "--disable-component-update", "--disable-sync", "--disable-extensions", "--disable-default-apps", "--metrics-recording-only", "--no-proxy-server", "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check", "--force-device-scale-factor=1", f"--user-data-dir={root/'browser-profile'}", f"--window-size={width},900", "--virtual-time-budget=15000", "--dump-dom", url], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
                    match = re.search(r'<pre id="auth-qa-result">(.*?)</pre>', completed.stdout, re.S)
                    self.assertIsNotNone(match, completed.stderr[-1000:]+completed.stdout[-1500:])
                    result = json.loads(html.unescape(match.group(1)))
                    self.assertTrue(result["passed"], result)
                finally:
                    server.should_exit = True
                    thread.join(timeout=5)
                    sock.close()

    def test_login_logout_flow_desktop(self):
        self.run_flow(1280)

    def test_login_logout_flow_narrow(self):
        self.run_flow(390)
