"""Drives a real browser from the tests, through the driver each browser comes with. Only Python's standard library."""

import base64
import json
import os
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request

# name -> (its driver, where GitHub's machines keep it, how to ask for a window nobody sees)
DRIVERS = {
    "chrome": ("chromedriver", "CHROMEWEBDRIVER", {"goog:chromeOptions": {"args": ["--headless=new", "--no-sandbox"]}}),
    "firefox": ("geckodriver", "GECKOWEBDRIVER", {"moz:firefoxOptions": {"args": ["-headless"]}}),
    "safari": ("safaridriver", "", {}),
}
WANTED = os.environ.get("CODEMAP_BROWSER", "chrome")  # which one the tests use


def driver(name=WANTED):
    program, folder, _ = DRIVERS[name]
    return shutil.which(program, path=os.pathsep.join([os.environ.get(folder, ""), os.environ.get("PATH", "")]))


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Browser:
    """One browser with an empty profile of its own."""

    def __init__(self, name=WANTED):
        port, self.profile = free_port(), tempfile.mkdtemp()
        self.proc = subprocess.Popen(
            [driver(name), *(["-p", str(port)] if name == "safari" else ["--port=%d" % port])],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.at = "http://127.0.0.1:%d" % port
        try:
            wants = json.loads(json.dumps(DRIVERS[name][2]))
            if name == "chrome":
                wants["goog:chromeOptions"]["args"].append("--user-data-dir=" + self.profile)
            if name == "firefox" and os.environ.get("CODEMAP_FIREFOX"):
                wants["moz:firefoxOptions"]["binary"] = os.environ["CODEMAP_FIREFOX"]
            wants.update(browserName=name, acceptInsecureCerts=name != "safari")
            for tries in range(100):
                try:
                    made = self.ask("POST", "/session", {"capabilities": {"alwaysMatch": wants}})
                    break
                except urllib.error.HTTPError as e:
                    raise RuntimeError(e.read().decode("utf-8", "replace")[:500]) from None
                except OSError:
                    if tries == 99:
                        raise
                    time.sleep(0.1)
            self.at += "/session/" + made["sessionId"]
            self.version = "%s %s" % (name, made["capabilities"].get("browserVersion"))
        except BaseException:
            self.proc.terminate()
            raise

    def ask(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(self.at + path, data, {"Content-Type": "application/json"}, method=method)
        with urllib.request.urlopen(r, timeout=60) as got:
            return json.loads(got.read().decode("utf-8"))["value"]

    def go(self, url):
        self.ask("POST", "/url", {"url": url})

    def run(self, script, *args):
        return self.ask("POST", "/execute/sync", {"script": script, "args": list(args)})

    def click(self, selector):
        found = self.ask("POST", "/element", {"using": "css selector", "value": selector})
        self.ask("POST", "/element/%s/click" % next(iter(found.values())), {})

    def type(self, selector, text):
        found = self.ask("POST", "/element", {"using": "css selector", "value": selector})
        self.ask("POST", "/element/%s/value" % next(iter(found.values())), {"text": text})

    def text(self, selector):
        return self.run("const e = document.querySelector(arguments[0]); return e && e.textContent", selector)

    def until(self, script, *args, seconds=20):
        """Waits for this to be true, and says whether it ever was."""
        end = time.time() + seconds
        while time.time() < end:
            try:
                if self.run("return " + script, *args):
                    return True
            except urllib.error.HTTPError:
                pass  # the page is just being replaced
            time.sleep(0.03)
        return False

    def reads(self, selector, text, seconds=20):
        return self.until(
            "(document.querySelector(arguments[0]) || {}).textContent === arguments[1]", selector, text, seconds=seconds
        )

    def picture(self, path):
        with open(path, "wb") as fh:
            fh.write(base64.b64decode(self.ask("GET", "/screenshot")))

    def close(self):
        try:
            self.ask("DELETE", "")
        except OSError:
            pass
        self.proc.terminate()
        self.proc.wait(10)
        shutil.rmtree(self.profile, True)
