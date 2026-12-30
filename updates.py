"""Hearth updates itself from the releases of its GitHub repository.

A release holds Hearth-windows.zip, made by .github/workflows/build.yml. The download is checked against the SHA-256 that
GitHub lists for it. Then update.ps1 from the new version waits for this window to close, swaps the files and starts Hearth.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

VERSION = "2.1.0"  # a new number on the main branch makes GitHub publish a release
REPO = "MochiBoy9/hearth"
ASSET = "Hearth-windows.zip"
PAGE = f"https://github.com/{REPO}/releases/latest"
EVERY = 12 * 3600
MAX_BYTES = 500_000_000


def number(text):
    """'v2.1' -> (2, 1, 0, 0), or None if it is not a version."""
    m = re.fullmatch(r"v?(\d+(?:\.\d+){0,3})", str(text or "").strip())
    return tuple(([int(n) for n in m[1].split(".")] + [0, 0, 0])[:4]) if m else None


def _open(url, kind="application/octet-stream"):
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "hearth", "Accept": kind}), timeout=30)


def latest():
    """The newest release as {version, notes, url, sha256}, or None if there is nothing usable."""
    try:
        with _open(f"https://api.github.com/repos/{REPO}/releases/latest", "application/vnd.github+json") as r:
            d = json.load(r)
    except urllib.error.HTTPError as e:
        if e.code == 404:  # nothing released yet
            return None
        raise ValueError(f"GitHub answered with an error ({e.code}). Try again later.") from e
    except (OSError, ValueError) as e:
        raise ValueError(f"Could not reach GitHub: {e}") from e
    asset = next((a for a in d.get("assets") or [] if a.get("name") == ASSET), {})
    url, digest = str(asset.get("browser_download_url")), str(asset.get("digest"))
    if not number(d.get("tag_name")) or not url.startswith(f"https://github.com/{REPO}/releases/download/") \
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        return None
    return {"version": d["tag_name"].lstrip("v"), "notes": str(d.get("body") or "")[:4000], "url": url, "sha256": digest[7:]}


class Updater:
    """States: idle, available, downloading, ready, installing, error."""

    def __init__(self, hub):
        self.hub, self.dir = hub, hub.home / ".hearth" / "update"
        self.state, self.error, self.pct, self.release = "idle", "", 0, None
        self.lock, self.closed = threading.Lock(), threading.Event()
        self.quit = lambda: None  # hearth.py connects this to the window

    @property
    def app(self):
        """The program folder, or None when Hearth runs from source."""
        folder = Path(sys.executable).parent
        return folder if os.name == "nt" and getattr(sys, "frozen", False) and (folder / "_internal").is_dir() else None

    def info(self):
        r = self.release or {}
        return {"version": VERSION, "latest": r.get("version", ""), "notes": r.get("notes", ""), "state": self.state,
                "error": self.error, "pct": self.pct, "auto": self.hub.config.get("updates") is not False,
                "installed": bool(self.app), "page": PAGE}

    def _set(self, state, error="", pct=0):
        self.state, self.error, self.pct = state, error, pct
        self.hub.emit(None, "update", update=self.info())

    def start(self):
        """Tidy up after the last update, then look for a new version now and then."""
        failed = self.dir / "failed.txt"
        if failed.exists():
            self.error = "The last update did not install, so the earlier version was kept. " + \
                failed.read_text("utf-8-sig", "replace").strip()[:500]
            self.state = "error"
        shutil.rmtree(self.dir, ignore_errors=True)
        threading.Thread(target=self._watch, daemon=True).start()

    def close(self):
        self.closed.set()

    def _watch(self):
        while not self.closed.is_set():
            if self.hub.config.get("updates") is not False:
                try:
                    self.check()
                except ValueError:
                    pass  # offline is fine, the next look will do
            self.closed.wait(EVERY)

    def check(self):
        found = latest()
        with self.lock:
            if self.state in ("downloading", "ready", "installing"):
                return self.info()
            newer = found and number(found["version"]) > number(VERSION)
            self.release = found if newer else None
            # keep a message about a failed update visible, the button to try again is next to it
            self._set("available" if newer else "idle", self.error if newer else "")
        return self.info()

    def begin(self):
        """Download and install. Also finishes an update that had to wait."""
        if not self.app:
            raise ValueError("This copy runs from source. Update it with git pull.")
        with self.lock:
            if self.state == "ready":
                work = self.install
            elif self.release and self.state in ("available", "error"):
                self._set("downloading")
                work = self._download_and_install
            else:
                raise ValueError("There is no update to install right now.")
        if work == self.install:
            return work()
        threading.Thread(target=work, daemon=True).start()

    def _download_and_install(self):
        try:
            self._download()
        except (OSError, ValueError, zipfile.BadZipFile) as e:
            return self._set("error", f"The update could not be downloaded: {e}")
        self._set("ready")
        try:
            self.install()
        except ValueError as e:
            self._set("ready", str(e))

    def _download(self):
        shutil.rmtree(self.dir, ignore_errors=True)
        self.dir.mkdir(parents=True, exist_ok=True)
        target, seen, sha = self.dir / ASSET, 0, hashlib.sha256()
        with _open(self.release["url"]) as r, open(target, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            while chunk := r.read(1 << 18):
                seen += len(chunk)
                if seen > MAX_BYTES:
                    raise ValueError("the file is too big")
                f.write(chunk)
                sha.update(chunk)
                pct = min(100, 100 * seen // total) if total else 0
                if pct != self.pct:
                    self._set("downloading", pct=pct)
        if sha.hexdigest() != self.release["sha256"]:
            target.unlink()
            raise ValueError("the file does not match the one on GitHub")
        with zipfile.ZipFile(target) as z:
            z.extractall(self.dir / "new")
        target.unlink()
        for part in ("Hearth.exe", "update.ps1", "version.txt", "_internal"):
            if not (self.dir / "new" / "Hearth" / part).exists():
                raise ValueError(f"{part} is missing from the release")

    def install(self):
        """Hand over to update.ps1 and close. It starts Hearth again when it is done."""
        if any(s.busy for s in self.hub.sessions.values()):
            raise ValueError("Hearth is still working. Update when it has finished.")
        if any(d["state"] == "running" for d in self.hub.downloads.list()):
            raise ValueError("A model is still downloading. Update when it has finished.")
        app = self.app
        try:  # no administrator rights are asked for, so the folder has to be writable
            with tempfile.TemporaryFile(dir=app):
                pass
        except OSError as e:
            raise ValueError(f"Hearth may not change its own folder: {app}") from e
        with self.lock:
            if self.state != "ready":
                return
            self._set("installing")
        shell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        try:
            subprocess.Popen([str(shell), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                              str(self.dir / "new" / "Hearth" / "update.ps1"), "-To", str(app), "-ProcessId", str(os.getpid())],
                             cwd=tempfile.gettempdir(), env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"},
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as e:
            self._set("ready")
            raise ValueError(f"The update could not start: {e}") from e
        self.quit()
