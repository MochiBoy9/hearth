"""Finding and downloading models from inside Hearth: Ollama's library and Hugging Face, installed through Ollama."""
import json
import os
import re
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from providers import Cancel, ProviderError, _json, _stream

REF = re.compile(r"[\w.-]+(?:/[\w.-]+){0,3}(?::[\w.-]+)?")
QUANT = re.compile(r"((?:UD-)?(?:IQ|TQ|Q|BF|F)\d+(?:_[A-Z0-9]+)*)(?:-\d{5}-of-\d{5})?\.gguf$", re.I)
CATALOG = Path(__file__).resolve().parent / "catalog.json"


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "local-agent", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise ValueError("Not found." if e.code in (401, 404) else f"The site answered with an error ({e.code}).") from e
    except (OSError, ValueError) as e:
        raise ValueError(f"Could not reach the model site: {e}") from e


def fit(size_gb, gpu_gb):
    """How a model file of this size sits on this graphics card."""
    if not gpu_gb or not size_gb:
        return "unknown"
    room = gpu_gb * 1.074 - size_gb  # card memory in the same units as file sizes
    return "good" if room >= 3.3 else "tight" if room >= 2.4 else "big"


def catalog(gpu_gb):
    try:
        items = json.loads(CATALOG.read_text("utf-8"))
    except (OSError, ValueError):
        return []
    return [{**m, "fit": fit(m["size_gb"], gpu_gb)} for m in items]


def search(query):
    """Hugging Face repositories that hold GGUF files, most downloaded first."""
    q = urllib.parse.urlencode({"search": query, "filter": "gguf", "sort": "downloads", "direction": -1, "limit": 25})
    return [{"id": m["id"], "downloads": m.get("downloads") or 0, "likes": m.get("likes") or 0}
            for m in _get("https://huggingface.co/api/models?" + q) if REF.fullmatch(m.get("id", ""))]


def versions(repo, gpu_gb):
    """The compressed versions (quants) in one repository, with size and fit."""
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo or ""):
        raise ValueError("Not a repository name.")
    sizes, extra = {}, 0
    for f in _get(f"https://huggingface.co/api/models/{repo}/tree/main?recursive=1"):
        path = f.get("path", "")
        if "mmproj" in path.lower():
            extra = max(extra, f.get("size") or 0)
            continue
        m = QUANT.search(path)
        if m:
            sizes[m.group(1)] = sizes.get(m.group(1), 0) + (f.get("size") or 0)
    return {"repo": repo, "vision_gb": round(extra / 1e9, 1), "versions": [
        {"quant": k, "ref": f"hf.co/{repo}:{k}", "size_gb": round(v / 1e9, 1), "fit": fit(v / 1e9, gpu_gb)}
        for k, v in sorted(sizes.items(), key=lambda t: -t[1])]}


def library(ref, gpu_gb):
    """Look a name like qwen3:8b up in Ollama's library."""
    if not REF.fullmatch(ref or "") or ref.startswith("hf.co/"):
        raise ValueError("Not a model name.")
    name, _, tag = ref.partition(":")
    path = name if "/" in name else "library/" + name
    d = _get(f"https://registry.ollama.ai/v2/{path}/manifests/{tag or 'latest'}")
    size = sum(x.get("size") or 0 for x in d.get("layers") or [])
    return {"ref": f"{name}:{tag or 'latest'}", "size_gb": round(size / 1e9, 1), "fit": fit(size / 1e9, gpu_gb)}


class Downloads:
    """Runs `ollama pull` jobs through Ollama's API and reports progress to every window."""

    def __init__(self, hub):
        self.hub, self.items, self.cancels = hub, {}, {}
        self.lock = threading.Lock()

    def list(self):
        with self.lock:
            return [dict(v) for v in self.items.values()]

    def start(self, ref, size_gb=None):
        ollama = self.hub.providers.get("ollama")
        if not REF.fullmatch(ref or ""):
            raise ValueError("Not a model name.")
        folder = Path(os.environ.get("OLLAMA_MODELS") or self.hub.home / ".ollama" / "models")
        probe = next((p for p in (folder, *folder.parents) if p.exists()), None)
        if probe and size_gb and shutil.disk_usage(probe).free < (size_gb + 3) * 1e9:
            raise ValueError(f"There is not enough free disk space for {size_gb} GB.")
        with self.lock:
            if self.items.get(ref, {}).get("state") == "running":
                return
            self.items[ref] = {"ref": ref, "state": "running", "status": "Starting", "done": 0, "total": 0, "speed": 0}
            cancel = self.cancels[ref] = Cancel()
        threading.Thread(target=self._run, args=(ollama, ref, cancel), daemon=True).start()

    def cancel(self, ref):
        if ref in self.cancels:
            self.cancels[ref].set()

    def dismiss(self, ref):
        with self.lock:
            if self.items.get(ref, {}).get("state") != "running":
                self.items.pop(ref, None)
        self._tell()

    def _tell(self):
        self.hub.emit(None, "downloads", items=self.list())

    def _run(self, ollama, ref, cancel):
        item, parts, mark = self.items[ref], {}, None
        last = 0
        try:
            for line in _stream(ollama.base, "/api/pull", {"model": ref, "stream": True}, cancel):
                d = json.loads(line)
                if d.get("error"):
                    raise ProviderError(d["error"])
                if d.get("digest") and d.get("total"):
                    parts[d["digest"]] = (d.get("completed") or 0, d["total"])
                done, total = (sum(x) for x in zip(*parts.values())) if parts else (0, 0)
                s = d.get("status", "")
                item.update(done=done, total=total, status="Downloading" if s.startswith("pulling ") and parts else
                            s.capitalize())
                if s == "success":
                    item["state"] = "done"
                now = time.time()
                if mark is None and done:  # a continued download starts with what is already there
                    mark = (now, done)
                elif mark and now - mark[0] > 3:
                    item["speed"] = max(0, (done - mark[1]) / (now - mark[0]))
                    mark = (now, done)
                if now - last > 0.5:
                    last = now
                    self._tell()
            if cancel.is_set():
                item.update(state="stopped", status="Stopped. Starting it again continues where it left off.")
            elif item["state"] != "done":
                raise ProviderError("The download ended early. Start it again to continue.")
        except (ProviderError, ValueError) as e:
            text = str(e)
            if "412" in text or "newer version" in text:
                text = "This model needs a newer version of Ollama. Update Ollama, then try again."
            item.update(state="failed", status=text)
        if item["state"] == "done":
            item["status"] = "Installed"
            self.hub.refresh()
            self.hub.emit(None, "models", models=self.hub.models, providers=self.hub.status)
        self._tell()

    def remove(self, name):
        """Delete an installed model from Ollama."""
        _json(self.hub.providers["ollama"].base, "/api/delete", {"model": name}, timeout=30, method="DELETE")
