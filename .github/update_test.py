"""Runs on GitHub's Windows machines: installs an older Hearth and lets it update itself to the build in dist.

The older copy is the same source with a lower version, which gets its "release" from this script instead of GitHub.
Do not run it on your own computer, because it replaces the installed Hearth.
"""
import functools
import hashlib
import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

if not os.environ.get("GITHUB_ACTIONS"):
    sys.exit("This test replaces the installed Hearth, so it only runs on GitHub.")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import updates  # noqa: E402

NOTE = Path.home() / ".hearth" / "instance.json"
APP = Path(os.environ["LOCALAPPDATA"]) / "Programs" / "Hearth"


def run(script):
    subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)], check=True)


def ask(name):
    d = json.loads(NOTE.read_text("utf-8"))
    req = urllib.request.Request(f"http://127.0.0.1:{d['port']}/api/{name}", b"{}", {"X-Hearth-Token": d["token"]})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)["result"]


def wait(what, test, seconds=150):
    end = time.time() + seconds
    while time.time() < end:
        try:
            if test():
                return print("ok:", what, flush=True)
        except (OSError, ValueError, KeyError):
            pass  # not started yet, or restarting
        time.sleep(1)
    for f in (Path.home() / ".hearth").rglob("*.*"):
        if f.name in ("hearth.log", "failed.txt"):
            print(f, f.read_text("utf-8", "replace"))
    sys.exit(f"Did not happen: {what}")


zipped = ROOT / updates.ASSET
files = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(
    http.server.SimpleHTTPRequestHandler, directory=str(ROOT)))
threading.Thread(target=files.serve_forever, daemon=True).start()
release = {"version": updates.VERSION, "notes": "", "sha256": hashlib.sha256(zipped.read_bytes()).hexdigest(),
           "url": f"http://127.0.0.1:{files.server_port}/{updates.ASSET}"}

older = Path(tempfile.mkdtemp()) / "hearth"
shutil.copytree(ROOT, older, ignore=shutil.ignore_patterns(".git", "dist", "*.zip"))
source = (older / "updates.py").read_text("utf-8")
(older / "updates.py").write_text(source.replace(f'VERSION = "{updates.VERSION}"', 'VERSION = "0.0.1"')
                                  + f"\n\ndef latest():\n    return {release!r}\n", "utf-8")
run(older / "build.ps1")
run(older / "dist" / "Hearth" / "install.ps1")
(APP / "_internal" / "left-over.txt").write_text("from the older version")
(APP / "mine.txt").write_text("not Hearth's")

subprocess.Popen([str(APP / "Hearth.exe")])
wait("the older version runs and sees the update", lambda: (u := ask("boot")["update"])["version"] == "0.0.1"
     and u["state"] == "available" and u["installed"])
ask("update_begin")
wait("the new version runs", lambda: ask("boot")["update"]["version"] == updates.VERSION)
assert (APP / "version.txt").read_text().strip() == updates.VERSION
assert not (APP / "_internal" / "left-over.txt").exists()
assert (APP / "mine.txt").exists()
print("ok: files are replaced, and other files are left alone")
subprocess.run(["taskkill", "/IM", "Hearth.exe", "/F", "/T"])
