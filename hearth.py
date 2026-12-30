"""Hearth: a coding agent window for local models (Ollama and LM Studio).

  Hearth.exe [folder]                    open the window (or: python hearth.py)
  python hearth.py -p "question"         answer once in the terminal and exit
  python hearth.py --list                show the models Hearth can see

The server listens on 127.0.0.1 and every
request needs a secret that is created at start, because the API can run commands.
"""
import argparse
import base64
import json
import mimetypes
import os
import queue
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

import models
import tools as T
from engine import MODES, Hub
from extensions import NO_WINDOW, RULESETS
from updates import VERSION

HERE = Path(__file__).resolve().parent
CSP = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
       "connect-src 'self'; frame-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
STATIC = {"app.js": "text/javascript", "app.css": "text/css", "icon.svg": "image/svg+xml"}
IMAGES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp",
          ".svg": "image/svg+xml", ".bmp": "image/bmp"}
SAFE_TO_OPEN = {*IMAGES, ".txt", ".md", ".csv", ".json", ".log", ".pdf", ".html", ".htm", ".docx", ".xlsx", ".pptx", ".xml",
                ".yaml", ".yml", ".toml", ".css", ".mp3", ".wav", ".mp4"}
PREVIEW_PARTS = {*IMAGES, ".css", ".js", ".mjs", ".json", ".woff", ".woff2", ".ttf", ".csv", ".txt"}


class Api:
    """One method per action. Each gets the request body and returns something JSON can hold."""

    def __init__(self, hub):
        self.hub, self.host, self.previews = hub, Host(), {}

    def _s(self, b):
        return self.hub.open_session(b.get("session"))

    def boot(self, b):
        self.hub.first_look()
        return {**self.models({}), "sessions": self.hub.list_sessions(), "recent": self.hub.config.get("recent") or [],
                "home": str(self.hub.home / "Hearth"), "downloads": self.hub.downloads.list(), "update": self.hub.updates.info()}

    def models(self, b):
        if b.get("refresh"):
            self.hub.refresh()
        return {"models": self.hub.models, "providers": self.hub.status, "gpu_gb": round(self.hub.gpu or 0, 1)}

    def sessions(self, b):
        return self.hub.list_sessions()

    def new(self, b):
        own = self.hub.home / "Hearth"  # where files go when no project is open
        cwd = os.path.abspath(os.path.expanduser(b.get("cwd") or str(own)))
        if cwd == str(own):
            own.mkdir(exist_ok=True)
        if not os.path.isdir(cwd):
            raise ValueError(f"Folder not found: {cwd}")
        recent = [r for r in self.hub.config.get("recent") or [] if r != cwd]
        self.hub.config["recent"] = [cwd, *recent][:8]
        self.hub.config.save()
        s = self.hub.new_session(cwd)
        threading.Thread(target=s.connect_mcp, daemon=True).start()
        return s.state()

    def open(self, b):
        known = b.get("session") in self.hub.sessions
        s = self._s(b)
        if not known:
            threading.Thread(target=s.connect_mcp, daemon=True).start()
        return s.state()

    def delete(self, b):
        self.hub.delete_session(b.get("session"))
        return self.hub.list_sessions()

    def send(self, b):
        self._s(b).send(str(b.get("text", "")), b.get("images") or (), b.get("files") or ())

    def stop(self, b):
        self._s(b).stop()

    def answer(self, b):
        self._s(b).answer(b.get("id"), b.get("answer"))

    def rewind(self, b):
        s = self._s(b)
        return {**s.rewind(), "state": s.state()}

    def context(self, b):
        return self._s(b).context_report()

    def set(self, b):
        s, k, v = self._s(b), b.get("key"), b.get("value")
        cfg = self.hub.config
        if k == "mode" and v in MODES:
            s.mode = v
        elif k == "think" and v in ("default", "off", "low", "medium", "high"):
            s.think = cfg["think"] = v
        elif k == "model":
            m = self.hub.find_model(v["provider"], v["name"])
            if not m:
                raise ValueError("That model is not available any more.")
            if s.busy:
                raise ValueError("Stop Hearth before changing the model.")
            s.set_model(m)
            cfg["model"] = {"provider": m["provider"], "name": m["name"]}
        elif k == "ctx":
            s.ctx = max(2048, min(int(v), s.model["max_ctx"] or 1_048_576))
            cfg.setdefault("ctx", {})[f"{s.model['provider']}/{s.model['name']}"] = s.ctx
        elif k == "internet" and v in ("on", "smart", "off"):
            cfg["internet"] = v
        elif k == "ruleset" and v in ("auto", *RULESETS):
            cfg["ruleset"] = v
        elif k == "rule":
            on = set(cfg.get("rules_on") or []) ^ {v}
            cfg["rules_on"] = sorted(on)
        elif k == "plugin":
            cfg["plugins_off"] = sorted(set(cfg.get("plugins_off") or []) ^ {v})
            s.ext.reload()
        elif k == "trust":  # a hook group or MCP server, by fingerprint
            cfg["trusted"] = sorted(set(cfg.get("trusted") or []) ^ {v})
            s.ext.reload()
            if v.startswith("mcp:"):
                threading.Thread(target=s.connect_mcp, daemon=True).start()
        elif k == "reload":
            s.ext.reload()
        else:
            raise ValueError("Unknown setting.")
        cfg.save()
        return s.state()

    def save_rule(self, b):
        name = "".join(c for c in str(b.get("name", "")) if c.isalnum() or c in " -_").strip()[:40]
        if not name:
            raise ValueError("Give the rule a name.")
        folder = self.hub.home / ".hearth" / "rules"
        folder.mkdir(parents=True, exist_ok=True)
        text = str(b.get("text", "")).strip()
        on = set(self.hub.config.get("rules_on") or [])
        if text:
            if not (folder / f"{name}.md").exists():
                on.add(name)
            (folder / f"{name}.md").write_text(text, "utf-8")
        else:
            (folder / f"{name}.md").unlink(missing_ok=True)
            on.discard(name)
        self.hub.config["rules_on"] = sorted(on)
        self.hub.config.save()
        s = self._s(b)
        s.ext.reload()
        return s.state()

    def files(self, b):
        s, q = self._s(b), str(b.get("q", "")).lower()
        out, end = [], time.time() + 1.0
        for f in T._walk(s.cwd):
            rel = f.relative_to(s.cwd).as_posix()
            if q in rel.lower():
                out.append(rel)
            if len(out) >= 200 or time.time() > end:
                break
        return sorted(out, key=lambda r: (q not in r.rsplit("/", 1)[-1].lower(), len(r)))[:12]

    def pick_folder(self, b):
        return self.host.pick_folder()

    # -- models --
    def catalog(self, b):
        return {"items": models.catalog(self.hub.gpu), "gpu_gb": round(self.hub.gpu or 0, 1),
                "downloads": self.hub.downloads.list()}

    def model_search(self, b):
        q = str(b.get("q", "")).strip()[:100]
        out = {"library": None, "repos": []}
        if re.fullmatch(r"[\w.-]+(/[\w.-]+)?(:[\w.-]+)?", q):
            try:
                out["library"] = models.library(q, self.hub.gpu)
            except ValueError:
                pass  # not a name in Ollama's library
        if q:
            out["repos"] = models.search(q)
        return out

    def model_versions(self, b):
        return models.versions(b.get("repo"), self.hub.gpu)

    def download(self, b):
        size = b.get("size_gb")
        self.hub.downloads.start(str(b.get("ref", "")), float(size) if size else None)
        return self.hub.downloads.list()

    def download_stop(self, b):
        self.hub.downloads.cancel(b.get("ref"))

    def download_dismiss(self, b):
        self.hub.downloads.dismiss(b.get("ref"))

    def remove_model(self, b):
        if any(s.busy and s.model and s.model["name"] == b.get("name") for s in self.hub.sessions.values()):
            raise ValueError("That model is working right now. Stop it first.")
        self.hub.downloads.remove(str(b.get("name", "")))
        self.hub.refresh()
        return self.models({})

    def start_ollama(self, b):
        exe = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama app.exe"
        if not exe.exists():
            raise ValueError("Ollama is not installed. Get it from ollama.com, then come back.")
        subprocess.Popen([str(exe)], creationflags=NO_WINDOW, close_fds=True)
        for _ in range(40):
            time.sleep(0.5)
            self.hub.refresh()
            if self.hub.status["ollama"]["ok"]:
                break
        return self.models({})

    # -- updates --
    def update_check(self, b):
        return self.hub.updates.check()

    def update_begin(self, b):
        self.hub.updates.begin()
        return self.hub.updates.info()

    def update_auto(self, b):
        self.hub.config["updates"] = bool(b.get("on"))
        self.hub.config.save()
        return self.hub.updates.info()

    # -- files shown in the chat --
    def _file(self, b):
        """Only files that were put into this conversation can be opened from the window."""
        s, path = self._s(b), str(b.get("path", ""))
        cards = [c for m in s.messages for c in m.get("files", [])]
        cards += [m["ui"]["file"] for m in s.messages if (m.get("ui") or {}).get("file")]
        if path not in {c["path"] for c in cards}:
            raise ValueError("That file is not part of this conversation.")
        p = Path(path)
        if not p.is_file():
            raise ValueError(f"{p.name} has been moved or deleted.")
        return p

    def file_read(self, b):
        p = self._file(b)
        kind, size = p.suffix.lower().lstrip("."), p.stat().st_size
        d = {"name": p.name, "path": str(p), "ext": kind, "size": size, "text": None, "image": None, "preview": None}
        if f".{kind}" in IMAGES and size < 25_000_000:
            d["image"] = f"data:{IMAGES['.' + kind]};base64," + base64.b64encode(p.read_bytes()).decode()
        elif size < 3_000_000:
            raw = p.read_bytes()
            if b"\0" not in raw[:8000]:
                d["text"] = raw.decode("utf-8", "replace")
        if kind in ("html", "htm"):
            key = next((k for k, v in self.previews.items() if v == p), None) or secrets.token_urlsafe(12)
            self.previews[key] = p
            d["preview"] = f"/preview/{key}/{quote(p.name)}"
        return d

    def file_save(self, b):
        """Copy into the Downloads folder, never over something that is already there."""
        p = self._file(b)
        folder = self.hub.home / "Downloads"
        folder.mkdir(exist_ok=True)
        target, n = folder / p.name, 1
        while target.exists():
            target, n = folder / f"{p.stem} ({n}){p.suffix}", n + 1
        shutil.copyfile(p, target)
        return {"path": str(target), "name": target.name}

    def file_reveal(self, b):
        p = self._file(b)
        if os.name == "nt":
            subprocess.Popen(f'explorer /select,"{p}"')
        else:
            webbrowser.open(p.parent.as_uri())

    def file_open(self, b):
        """Open in the usual program. Files that could run code are only shown in their folder."""
        p = self._file(b)
        if p.suffix.lower() in SAFE_TO_OPEN and os.name == "nt":
            os.startfile(p)
        else:
            self.file_reveal(b)

    def forget(self, b):
        """Take back a remembered permission."""
        s, kind, value = self._s(b), b.get("kind"), b.get("value")
        if kind == "session":
            s.session_allow.discard(value)
        elif kind == "project":
            s.remember("project_allow", value, keep=False)
        elif kind == "folder":
            s.extra_dirs.discard(value)
            s.remember("project_dirs", value, keep=False)
        return s.state()

    def focus(self, b):
        self.host.focus()
        if b.get("folder"):
            self.hub.emit(None, "open_folder", folder=b["folder"])


class Host:
    """What the window can do on the computer. desktop.py replaces this with native versions."""

    def pick_folder(self):
        import ast
        code = ("import tkinter as t, tkinter.filedialog as d; r=t.Tk(); r.withdraw(); r.attributes('-topmost',True);"
                "print(ascii(d.askdirectory(title='Choose a project folder')))")
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, creationflags=NO_WINDOW)
        if r.returncode:
            raise ValueError("The folder picker did not open.")
        picked = ast.literal_eval(r.stdout.strip() or "''")
        return os.path.abspath(picked) if picked else ""

    def focus(self):
        pass

    def quit(self):
        pass


def make_server(hub, token, port=0):
    api = Api(hub)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def _reply(self, status, body, kind="application/json", csp=CSP):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            if csp and kind.startswith(("text/html", "image/svg")):
                self.send_header("Content-Security-Policy", csp)
            self.end_headers()
            self.wfile.write(data)

        def _host_ok(self):
            # stops other websites from reaching this server through DNS tricks
            return self.headers.get("Host") in (f"127.0.0.1:{self.server.server_port}",
                                                f"localhost:{self.server.server_port}")

        def _allowed(self, given):
            return self._host_ok() and secrets.compare_digest(str(given or "").encode(), token.encode())

        def do_GET(self):
            u = urlsplit(self.path)
            name = u.path.removeprefix("/ui/")
            if self._host_ok() and u.path.startswith("/ui/") and name in STATIC:  # nothing secret in these
                return self._reply(200, (HERE / "ui" / name).read_bytes(), STATIC[name] + "; charset=utf-8")
            if self._host_ok() and u.path.startswith("/preview/"):
                return self._preview(u.path)
            given = (parse_qs(u.query).get("t") or [""])[0]
            if not self._allowed(given):
                return self._reply(403, {"error": "Open Hearth from its own window."})
            if u.path == "/":
                return self._reply(200, (HERE / "ui" / "index.html").read_bytes(), "text/html; charset=utf-8")
            if u.path == "/ping":
                return self._reply(200, {"ok": True})
            if u.path == "/events":
                return self._events()
            self._reply(404, {"error": "Not found"})

        def _preview(self, path):
            """A page the model made. It runs sandboxed: no access to Hearth, and no way out to the internet."""
            _, _, key, rel = path.split("/", 3) if path.count("/") >= 3 else ("", "", "", "")
            page = api.previews.get(key)
            if not page:
                return self._reply(404, {"error": "Not found"})
            target = (page.parent / unquote(rel)).resolve()
            is_page = target == page.resolve()
            if not target.is_file() or not is_page and (
                    target.suffix.lower() not in PREVIEW_PARTS or not target.is_relative_to(page.parent.resolve())):
                return self._reply(404, {"error": "Not found"})
            kind = "text/html" if is_page else mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            here = f"http://{self.headers.get('Host')}/preview/{key}/"
            self._reply(200, target.read_bytes(), kind + "; charset=utf-8" * kind.startswith("text/"), csp=(
                f"sandbox allow-scripts allow-modals; default-src 'unsafe-inline' 'unsafe-eval' data: blob: {here}; "
                f"connect-src {here}; form-action 'none'; base-uri 'none'"))

        def _events(self):
            q = queue.Queue()
            with hub.lock:
                hub.listeners.append(q)
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(b": hello\n\n")
                self.wfile.flush()
                while True:
                    try:
                        batch = [q.get(timeout=2)]  # short, so a closed window is noticed quickly
                        time.sleep(0.03)  # send a few words at a time instead of waking the window for each one
                        while not q.empty() and len(batch) < 200:
                            batch.append(q.get_nowait())
                        self.wfile.write(b"data: " + json.dumps(batch).encode() + b"\n\n")
                    except queue.Empty:
                        self.wfile.write(b": still here\n\n")
                    self.wfile.flush()
            except OSError:
                pass
            finally:
                self.close_connection = True
                with hub.lock:
                    hub.listeners.remove(q)

        def do_POST(self):
            size = int(self.headers.get("Content-Length") or 0)
            if not self._allowed(self.headers.get("X-Hearth-Token")) or size > 60_000_000:
                self.close_connection = True
                return self._reply(403, {"error": "Not allowed"})
            raw = self.rfile.read(size)
            name = urlsplit(self.path).path.removeprefix("/api/")
            fn = getattr(api, name, None) if not name.startswith("_") and name != "hub" else None
            if not callable(fn):
                return self._reply(404, {"error": "Not found"})
            try:
                body = json.loads(raw or b"{}")
                self._reply(200, {"ok": True, "result": fn(body if isinstance(body, dict) else {})})
            except (ValueError, T.ToolError) as e:
                self._reply(400, {"error": str(e)})
            except OSError as e:
                self._reply(500, {"error": f"{type(e).__name__}: {e}"})

    class Server(ThreadingHTTPServer):
        daemon_threads = True

        def handle_error(self, request, client_address):
            if not isinstance(sys.exc_info()[1], OSError):  # a closed window is not an error
                super().handle_error(request, client_address)

    server = Server(("127.0.0.1", port), Handler)
    server.api = api
    hub.updates.quit = lambda: api.host.quit()  # looked up late, because the window replaces the host
    return server


def open_window(url, home):
    """Open a plain app window. Returns its process, or None if only a normal browser tab was possible."""
    if os.name == "nt":
        bases = [os.environ.get(v, "") for v in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")]
        tries = [Path(b) / p for p in ("Microsoft/Edge/Application/msedge.exe", "Google/Chrome/Application/chrome.exe")
                 for b in bases if b]
    else:
        tries = [Path(p) for n in ("google-chrome", "chromium", "microsoft-edge") if (p := shutil.which(n))]
    exe = next((t for t in tries if t.exists()), None)
    if not exe:
        webbrowser.open(url)
        return None
    # A private window in its own profile. Without this, Edge signs the Windows account into the new profile
    # and starts syncing the person's browsing data into it.
    private = "--inprivate" if "edge" in exe.name.lower() else "--incognito"
    return subprocess.Popen([str(exe), private, f"--app={url}", f"--user-data-dir={home / '.hearth' / 'app-window'}",
                             "--disable-features=msImplicitSignin,msForceBrowserSignIn,msEdgeImplicitSignIn",
                             "--disable-sync", "--no-first-run", "--no-default-browser-check", "--window-size=1320,880"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def running_instance(path):
    try:
        d = json.loads(path.read_text("utf-8"))
        with urllib.request.urlopen(f"http://127.0.0.1:{int(d['port'])}/ping?t={d['token']}", timeout=2) as r:
            return d if json.load(r).get("ok") else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def headless(hub, a):
    """Answer one prompt in the terminal. Anything that would need approval is refused."""
    hub.refresh()
    s = hub.new_session(a.folder)
    if a.model:
        m = hub.find_model(None, a.model)
        if not m:
            sys.exit(f"Model not found: {a.model}. Use --list to see what is available.")
        s.set_model(m)
    if a.ctx:
        s.ctx = a.ctx
    s.mode = a.mode
    s.connect_mcp()
    q = queue.Queue()
    hub.listeners.append(q)
    s.send(a.prompt)
    code = 0
    while True:
        e = q.get()
        kind = e["type"]
        if kind == "ask":
            print(f"  refused (needs approval): {e['ask'].get('tool', e['ask']['kind'])}", file=sys.stderr)
            s.answer(e["ask"]["id"], None)
        elif kind == "tool":
            print(f"* {e['call']['name']} {json.dumps(e['call']['args'])[:140]}", file=sys.stderr)
        elif kind == "result" and e["ui"].get("summary"):
            print(f"    {e['ui']['summary']}", file=sys.stderr)
        elif kind == "error":
            print("Error: " + e["text"], file=sys.stderr)
            code = 1
        elif kind == "busy" and not e["busy"]:
            break
    last = next((m["content"] for m in reversed(s.messages) if m["role"] == "assistant" and m["content"]), "")
    print(last)
    s.close()
    return code


def main():
    if sys.stderr is None:  # the packaged app has no console, so errors go to a file
        log = Path.home() / ".hearth" / "hearth.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        sys.stdout = sys.stderr = open(log, "w", encoding="utf-8", buffering=1)
    for stream in (sys.stdout, sys.stderr):
        if stream:
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(prog="hearth", description="A coding agent window for local models.")
    ap.add_argument("folder", nargs="?", default="", help="project folder")
    ap.add_argument("-p", "--prompt", help="answer once in the terminal")
    ap.add_argument("--model", help="model name, for -p")
    ap.add_argument("--ctx", type=int, help="context size, for -p")
    ap.add_argument("--mode", choices=MODES, default="default", help="permission mode, for -p")
    ap.add_argument("--list", action="store_true", help="list models")
    ap.add_argument("--no-window", action="store_true", help="print the address instead of opening a window")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--version", action="version", version="Hearth " + VERSION)
    a = ap.parse_args()
    a.folder = os.path.abspath(a.folder) if a.folder or a.prompt else ""
    if a.folder and not os.path.isdir(a.folder):
        sys.exit(f"Folder not found: {a.folder}")
    hub = Hub()
    if a.list:
        for m in hub.refresh():
            print(f"{m['provider']:9} {m['name']:48} {m['params']:>7} {m['quant']:10} max {m['max_ctx']}"
                  f"{'  tools' if m['tools'] else ''}{'  loaded' if m['loaded'] else ''}")
        for s in hub.status.values():
            if not s["ok"]:
                print(f"{s['label']}: not running")
        return 0
    if a.prompt:
        return headless(hub, a)

    note = hub.home / ".hearth" / "instance.json"
    other = None if a.no_window else running_instance(note)
    if other:  # already open, so bring that window forward
        body = json.dumps({"folder": a.folder}).encode()
        req = urllib.request.Request(f"http://127.0.0.1:{other['port']}/api/focus", body, {"X-Hearth-Token": other["token"]})
        try:
            urllib.request.urlopen(req, timeout=5).close()
            return 0
        except OSError:
            pass  # an older version that cannot be asked to come forward, so open a new window
    hub.warm_up()
    token = secrets.token_urlsafe(24)
    server = make_server(hub, token, a.port)
    url = f"http://127.0.0.1:{server.server_port}/?t={token}#{quote(a.folder)}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        if a.no_window:
            print(url, flush=True)
            threading.Event().wait()
        note.parent.mkdir(parents=True, exist_ok=True)
        note.write_text(json.dumps({"port": server.server_port, "token": token}), "utf-8")
        hub.updates.start()
        try:
            import desktop
        except ImportError:  # running from source without pywebview
            desktop = None
        window = None if desktop else open_window(url, hub.home)
        if desktop:
            desktop.run(server, hub, url)
        elif window:
            # Edge can linger after its window closes, so what counts is whether a window is still connected
            seen, last = False, time.time()
            while (window.poll() is None and not seen) or time.time() - last < 6:
                if hub.listeners:
                    seen, last = True, time.time()
                time.sleep(0.5)
        else:
            threading.Event().wait()
    except KeyboardInterrupt:
        pass
    finally:
        if not a.no_window:
            note.unlink(missing_ok=True)
        hub.close()
        server.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
