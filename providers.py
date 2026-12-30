"""Ollama and LM Studio clients: model discovery and streaming chat.

Hearth keeps one neutral message format and converts it per provider:
  {"role": "user"|"assistant"|"tool"|"system", "content": str, "thinking": str,
   "tool_calls": [{"id", "name", "args"}], "tool_call_id": str, "name": str, "images": [base64]}

chat() yields ("think", str), ("text", str), ("tool", call) and finally ("done", stats).
"""
import http.client
import json
import os
import re
import socket
import subprocess
import threading
import time
import uuid
from urllib.parse import urlsplit


class ProviderError(Exception):
    pass


class Cancel:
    """A stop flag that also breaks blocking network reads and child processes."""

    def __init__(self):
        self.flag = threading.Event()
        self._callbacks = []
        self._lock = threading.Lock()

    def is_set(self):
        return self.flag.is_set()

    def set(self):
        self.flag.set()
        with self._lock:
            callbacks, self._callbacks = self._callbacks, []
        for cb in callbacks:
            try:
                cb()
            except OSError:
                pass

    def on_cancel(self, cb):
        with self._lock:
            if not self.flag.is_set():
                self._callbacks.append(cb)
                return
        cb()

    def forget(self, cb):
        with self._lock:
            if cb in self._callbacks:
                self._callbacks.remove(cb)


def _connect(base, timeout):
    u = urlsplit(base)
    cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
    return cls(u.hostname, u.port, timeout=timeout), u.path.rstrip("/")


def _json(base, path, body=None, timeout=5, method=None):
    conn, prefix = _connect(base, timeout)
    try:
        if conn.host == "127.0.0.1":  # answers at once if it is there, but Windows takes two seconds to say it is not
            conn.timeout = min(timeout, 0.5)
            conn.connect()
            conn.sock.settimeout(timeout)
        data = None if body is None else json.dumps(body).encode()
        conn.request(method or ("GET" if body is None else "POST"), prefix + path, data, {"Content-Type": "application/json"})
        r = conn.getresponse()
        raw = r.read()
        if r.status >= 400:
            raise ProviderError(_err(raw, r.status))
        return json.loads(raw) if raw.strip() else {}
    except (OSError, http.client.HTTPException, ValueError) as e:
        raise ProviderError(f"{base} did not answer: {e}") from e
    finally:
        conn.close()


def _err(raw, status):
    try:
        e = json.loads(raw).get("error")
        e = e.get("message") if isinstance(e, dict) else e
        return f"{e} (HTTP {status})"
    except (ValueError, AttributeError):
        return f"HTTP {status}: {raw[:300].decode('utf-8', 'replace')}"


def _stream(base, path, body, cancel):
    """POST and yield response lines. The read has no timeout: a big prompt can take minutes."""
    conn, prefix = _connect(base, 10)
    sock = None

    def kill():
        if sock:
            sock.shutdown(socket.SHUT_RDWR)

    try:
        conn.connect()
        sock = conn.sock
        sock.settimeout(None)
        cancel.on_cancel(kill)
        conn.request("POST", prefix + path, json.dumps(body).encode(), {"Content-Type": "application/json"})
        r = conn.getresponse()
        if r.status >= 400:
            raise ProviderError(_err(r.read(), r.status))
        for line in r:
            if cancel.is_set():
                return
            line = line.strip()
            if line:
                yield line
    except (OSError, http.client.HTTPException, ValueError) as e:
        if not cancel.is_set():
            raise ProviderError(f"Lost the connection to {base}: {e}") from e
    finally:
        cancel.forget(kill)
        conn.close()


def _parse(line):
    try:
        return json.loads(line)
    except ValueError as e:
        raise ProviderError("The reply broke off in the middle of a line.") from e


def new_call(name, args, call_id=None):
    if isinstance(args, str):
        try:
            args = json.loads(args or "{}")
        except ValueError:
            args = {"_invalid_json": args}
    return {"id": call_id or "call_" + uuid.uuid4().hex[:10], "name": name or "",
            "args": args if isinstance(args, dict) else {"_invalid_json": str(args)}}


_TEXT_CALL = re.compile(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", re.S)


_XML_CALL = re.compile(r"(?:<tool_call>\s*)?<function=([\w.:-]+)>(.*?)</function>(?:\s*</tool_call>)?", re.S)
_XML_ARG = re.compile(r"<parameter=([\w.-]+)>\n?(.*?)\n?</parameter>", re.S)


def calls_from_text(text, specs=()):
    """Some local models print tool calls as text. Returns (clean_text, calls)."""
    calls = []
    known = {t["function"]["name"]: (t["function"].get("parameters") or {}).get("properties") or {} for t in specs}

    def take_xml(m):  # the way Qwen's coding models write them
        if m.group(1) not in known:
            return m.group(0)
        args = {}
        for key, value in _XML_ARG.findall(m.group(2)):
            if known[m.group(1)].get(key, {}).get("type", "string") != "string":
                try:
                    value = json.loads(value)
                except ValueError:
                    pass
            args[key] = value
        calls.append(new_call(m.group(1), args))
        return ""

    def take(m):
        try:
            d = json.loads(m.group(1))
            calls.append(new_call(d["name"], d.get("arguments", d.get("parameters", {}))))
            return ""
        except (ValueError, KeyError, TypeError):
            return m.group(0)

    clean = _XML_CALL.sub(take_xml, _TEXT_CALL.sub(take, text))
    return (clean.strip(), calls) if calls else (text, [])


def params_billions(text):
    m = re.search(r"([\d.]+)\s*([BMT])", str(text or ""), re.I)
    if not m:
        return None
    return float(m.group(1)) * {"M": 0.001, "B": 1, "T": 1000}[m.group(2).upper()]


class Ollama:
    id = "ollama"
    label = "Ollama"

    def __init__(self, base=None):
        host = base or os.environ.get("OLLAMA_HOST") or "http://127.0.0.1:11434"
        if "://" not in host:
            host = "http://" + host
        u = urlsplit(host)
        name = "127.0.0.1" if u.hostname in (None, "0.0.0.0", "localhost") else u.hostname
        self.base = f"{u.scheme}://{name}:{u.port or 11434}"
        self._show = {}

    def models(self):
        tags = _json(self.base, "/api/tags")["models"]
        running = {m["name"]: m for m in _json(self.base, "/api/ps").get("models") or []}
        out = []
        for m in tags:
            key = m.get("digest") or m["name"]
            if key not in self._show:
                self._show[key] = _json(self.base, "/api/show", {"model": m["name"]}, timeout=30)
            show = self._show[key]
            caps = show.get("capabilities") or []
            if "completion" not in caps and caps:
                continue  # embedding models
            info = show.get("model_info") or {}
            det = m.get("details") or {}
            live = running.get(m["name"])
            loaded = None
            if live:
                size = live.get("size") or 0
                loaded = {"ctx": live.get("context_length"),
                          "gpu_pct": round(100 * (live.get("size_vram") or 0) / size) if size else None}
            out.append({
                "provider": self.id, "name": m["name"], "size_gb": round(m.get("size", 0) / 1e9, 1),
                "params": det.get("parameter_size") or "", "params_b": params_billions(det.get("parameter_size")),
                "quant": det.get("quantization_level") or "",
                "max_ctx": next((v for k, v in info.items() if k.endswith(".context_length")), None),
                "tools": "tools" in caps, "thinking": "thinking" in caps, "vision": "vision" in caps,
                "loaded": loaded})
        return out

    def _convert(self, messages):
        last_user = max((i for i, m in enumerate(messages) if m["role"] == "user"), default=0)
        out = []
        for i, m in enumerate(messages):
            d = {"role": m["role"], "content": m.get("content") or ""}
            if m.get("images"):
                d["images"] = m["images"]
            if m.get("thinking") and i > last_user and not m.get("forgot"):
                d["thinking"] = m["thinking"]
            if m.get("tool_calls"):
                d["tool_calls"] = [{"function": {"name": c["name"], "arguments": c["args"]}} for c in m["tool_calls"]]
            if m["role"] == "tool":
                d["tool_name"] = m.get("name", "")
            out.append(d)
        return out

    def chat(self, model, messages, tools, ctx, think, cancel, max_tokens=None):
        body = {"model": model, "messages": self._convert(messages), "stream": True, "keep_alive": "30m",
                # say so when the context is full. Otherwise Ollama quietly drops the oldest part, and the task with it
                "shift": False, "truncate": False, "options": {"num_ctx": ctx}}
        if max_tokens:
            body["options"]["num_predict"] = max_tokens
        if tools:
            body["tools"] = tools
        if think and think != "default":
            body["think"] = False if think == "off" else think
        started, emitted = time.time(), False
        while True:
            try:
                for line in _stream(self.base, "/api/chat", body, cancel):
                    d = _parse(line)
                    if d.get("error"):
                        raise ProviderError(d["error"])
                    emitted = True
                    msg = d.get("message") or {}
                    if msg.get("thinking"):
                        yield "think", msg["thinking"]
                    if msg.get("content"):
                        yield "text", msg["content"]
                    for c in msg.get("tool_calls") or []:
                        f = c.get("function") or {}
                        yield "tool", new_call(f.get("name"), f.get("arguments") or {}, c.get("id"))
                    if d.get("done"):
                        ns = d.get("eval_duration") or 0
                        yield "done", {"prompt": d.get("prompt_eval_count") or 0, "output": d.get("eval_count") or 0,
                                       "tps": round((d.get("eval_count") or 0) / (ns / 1e9), 1) if ns else None,
                                       "reason": d.get("done_reason"), "seconds": round(time.time() - started, 1)}
                return
            except ProviderError as e:
                if "think" in body and "think" in str(e).lower() and not emitted:
                    del body["think"]  # this model does not support the chosen thinking level
                    continue
                raise


class LMStudio:
    id = "lmstudio"
    label = "LM Studio"

    def __init__(self, base=None):
        self.base = (base or os.environ.get("LMSTUDIO_HOST") or "http://127.0.0.1:1234").rstrip("/")
        if "://" not in self.base:
            self.base = "http://" + self.base

    def models(self):
        out = []
        for m in _json(self.base, "/api/v0/models").get("data", []):
            if m.get("type") not in ("llm", "vlm"):
                continue
            size = re.search(r"(?<![\w.])(\d+(?:\.\d+)?)b(?![a-z])", m["id"], re.I)
            loaded = None
            if m.get("state") == "loaded":
                loaded = {"ctx": m.get("loaded_context_length"), "gpu_pct": None}
            out.append({
                "provider": self.id, "name": m["id"], "size_gb": None,
                "params": size.group(1) + "B" if size else "", "params_b": float(size.group(1)) if size else None,
                "quant": m.get("quantization") or "", "max_ctx": m.get("max_context_length"),
                "tools": "tool_use" in (m.get("capabilities") or []), "thinking": False,
                "vision": m.get("type") == "vlm", "loaded": loaded})
        return out

    def _convert(self, messages):
        out = []
        for m in messages:
            d = {"role": m["role"], "content": m.get("content") or ""}
            if m.get("images"):
                d["content"] = [{"type": "text", "text": d["content"]}] + [
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64," + b}} for b in m["images"]]
            if m.get("tool_calls"):
                d["tool_calls"] = [{"id": c["id"], "type": "function", "function": {
                    "name": c["name"], "arguments": json.dumps(c["args"])}} for c in m["tool_calls"]]
            if m["role"] == "tool":
                d["tool_call_id"] = m.get("tool_call_id", "")
            out.append(d)
        return out

    def chat(self, model, messages, tools, ctx, think, cancel, max_tokens=None):
        body = {"model": model, "messages": self._convert(messages), "stream": True,
                "stream_options": {"include_usage": True}}
        if max_tokens:
            body["max_tokens"] = max_tokens
        if tools:
            body["tools"] = tools
        if think in ("low", "medium", "high"):
            body["reasoning_effort"] = think
        started, first, partial, usage, reason = time.time(), None, {}, {}, None
        for line in _stream(self.base, "/v1/chat/completions", body, cancel):
            if not line.startswith(b"data:"):
                continue
            data = line[5:].strip()
            if data == b"[DONE]":
                break
            d = _parse(data)
            if d.get("error"):
                raise ProviderError(str(d["error"]))
            usage = d.get("usage") or usage
            for ch in d.get("choices") or []:
                reason = ch.get("finish_reason") or reason
                delta = ch.get("delta") or {}
                first = first or time.time()
                if delta.get("reasoning_content") or delta.get("reasoning"):
                    yield "think", delta.get("reasoning_content") or delta["reasoning"]
                if delta.get("content"):
                    yield "text", delta["content"]
                for c in delta.get("tool_calls") or []:
                    slot = partial.setdefault(c.get("index", 0), {"id": None, "name": "", "args": ""})
                    slot["id"] = c.get("id") or slot["id"]
                    f = c.get("function") or {}
                    slot["name"] += f.get("name") or ""
                    slot["args"] += f.get("arguments") or ""
        if cancel.is_set():
            return
        for _, c in sorted(partial.items()):
            yield "tool", new_call(c["name"], c["args"], c["id"])
        n = usage.get("completion_tokens") or 0
        span = time.time() - (first or started)
        yield "done", {"prompt": usage.get("prompt_tokens") or 0, "output": n, "reason": reason,
                       "tps": round(n / span, 1) if n and span > 0.05 else None,
                       "seconds": round(time.time() - started, 1)}


def gpu_memory_gb():
    """Memory of the biggest NVIDIA card, or None when that is unknown."""
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=10,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        return max(int(x) for x in out.split()) / 1024
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def discover(providers):
    """Ask every provider for its models. Returns (models, status per provider)."""
    found = {}

    def ask(p):
        try:
            found[p.id] = p.models()
        except ProviderError as e:
            found[p.id] = e

    threads = [threading.Thread(target=ask, args=(p,), daemon=True) for p in providers.values()]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    models, status = [], {}
    for p in providers.values():
        r = found.get(p.id, ProviderError("no answer"))
        ok = isinstance(r, list)
        models += r if ok else []
        status[p.id] = {"ok": ok, "label": p.label, "base": p.base, **({"count": len(r)} if ok else {"error": str(r)})}
    return models, status
