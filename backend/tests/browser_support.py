"""Explicit completion/file checks for disposable local Chrome tests only."""
from contextlib import contextmanager
import json
from pathlib import Path
import subprocess
import tempfile
import time
from urllib.parse import urlsplit


def _cleanup_profile(directory):
    """Allow Windows children to release handles; never suppress cleanup failure."""
    path = Path(directory.name).resolve()
    if path.parent != Path(tempfile.gettempdir()).resolve() or not path.name.startswith("codepulse-browser-test-"):
        raise AssertionError("Cleanup is restricted to this test's disposable temp profile.")
    deadline = time.monotonic() + 5
    while True:
        try:
            directory.cleanup()
            return
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in {32, 33} or time.monotonic() >= deadline:
                raise
            time.sleep(.05)


@contextmanager
def disposable_profile():
    directory = tempfile.TemporaryDirectory(prefix="codepulse-browser-test-")
    try:
        yield directory.name
    finally:
        _cleanup_profile(directory)


def _stop_browser(process):
    """Reap only this test's Popen handle; never terminate browsers by name."""
    try:
        process.wait(timeout=5)
        return
    except subprocess.TimeoutExpired:
        pass
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        try:
            subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=10, check=False)
        except subprocess.TimeoutExpired:
            pass
    # taskkill can return nonzero while the original process is still alive.
    # The retained process handle identifies exactly our disposable browser.
    if process.poll() is None:
        try:
            process.kill()
        except PermissionError:
            if process.poll() is None:
                raise
    process.wait(timeout=10)


def run_chrome(args, *, timeout=45, download_directory=None, **unused):
    from websockets.sync.client import connect  # Already supplied by uvicorn[standard].
    url = args[-1]
    if urlsplit(url).hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise AssertionError("Browser test must target its own loopback server.")
    profile = Path(next(value.split("=", 1)[1] for value in args if value.startswith("--user-data-dir=")))
    if not (profile.name.startswith("codepulse-browser-test-") or profile.parent.name.startswith("codepulse-login-browser-")):
        raise AssertionError("Only a disposable CodePulse test profile is allowed.")
    profile.mkdir(parents=True, exist_ok=True)
    command_line = [value for value in args[:-1] if value != "--dump-dom" and not value.startswith("--virtual-time-budget=")]
    command_line.extend(["--remote-debugging-address=127.0.0.1", "--remote-debugging-port=0", "about:blank"])
    process = subprocess.Popen(command_line, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    websocket = None
    deadline = time.monotonic() + timeout
    network = []
    serial = 0
    dom = ""
    try:
        port_file = profile / "DevToolsActivePort"
        # Chrome may create this Windows file before releasing its write lock.
        # Wait for complete readable metadata within the existing startup deadline.
        while True:
            if process.poll() is not None or time.monotonic() >= deadline:
                raise AssertionError("Isolated Chrome did not expose its loopback test endpoint.")
            try:
                lines = port_file.read_text().splitlines()
                if len(lines) >= 2 and lines[0].isdigit() and lines[1].startswith("/"):
                    port, path = lines[:2]
                    break
            except (FileNotFoundError, PermissionError):
                pass
            time.sleep(.05)
        websocket = connect("ws://127.0.0.1:"+port+path, proxy=None, open_timeout=5, close_timeout=1, legacy=True, max_size=4*1024*1024)
        def command(method, params=None, session=None):
            nonlocal serial
            serial += 1
            message = dict(id=serial, method=method, params=params or {})
            if session: message["sessionId"] = session
            websocket.send(json.dumps(message))
            while time.monotonic() < deadline:
                try:
                    response = json.loads(websocket.recv(timeout=max(.05, min(5, deadline-time.monotonic()))))
                except TimeoutError:
                    continue  # Wait for this command, without resending it or retrying app requests.
                if response.get("method") == "Network.responseReceived":
                    record = response["params"]["response"]
                    if "/report?" in record["url"]:
                        network.append(dict(status=record["status"], mime=record["mimeType"],
                            disposition=next((v for k,v in record.get("headers",{}).items() if k.lower()=="content-disposition"),"")))
                if response.get("id") == serial:
                    if "error" in response:
                        message = response["error"].get("message", "")
                        if method == "Runtime.evaluate" and ("context was destroyed" in message or "Cannot find context" in message):
                            return {}  # Normal document replacement during login/logout navigation.
                        raise AssertionError(response["error"])
                    return response.get("result", {})
            raise AssertionError("Browser test command exceeded its existing timeout.")
        if download_directory is not None:
            command("Browser.setDownloadBehavior", dict(behavior="allow", downloadPath=str(download_directory), eventsEnabled=True))
        target = command("Target.createTarget", dict(url="about:blank"))["targetId"]
        session = command("Target.attachToTarget", dict(targetId=target, flatten=True))["sessionId"]
        size = next((value.split("=",1)[1] for value in args if value.startswith("--window-size=")), "1280,900")
        width,height = map(int,size.split(","))
        command("Network.enable", session=session)
        command("Emulation.setDeviceMetricsOverride", dict(width=width,height=height,deviceScaleFactor=1,mobile=width<600), session)
        command("Page.navigate", dict(url=url), session)
        complete = False
        while time.monotonic() < deadline:
            result = command("Runtime.evaluate", dict(expression="JSON.stringify({complete:!!document.querySelector('#qa-result,#auth-qa-result'),html:document.documentElement.outerHTML})", returnByValue=True), session)
            value = json.loads(result.get("result", {}).get("value", "{}"))
            dom = value.get("html", "")
            if value.get("complete"):
                complete = True
                break
            time.sleep(.025)
        if not complete: raise AssertionError("Browser did not produce its completion marker: " + dom[-1500:])
        if download_directory is not None:
            directory=Path(download_directory)
            while time.monotonic()<deadline and (not list(directory.glob('*.pdf')) or list(directory.glob('*.crdownload'))):
                time.sleep(.025)
        result = subprocess.CompletedProcess(args, 0, stdout=dom, stderr="")
        result.network_reports = network
        return result
    finally:
        if websocket:
            try: websocket.send(json.dumps(dict(id=serial+1, method="Browser.close")))
            except Exception: pass
            websocket.close()
        _stop_browser(process)
