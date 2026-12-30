"""Minimal MCP client: stdio and streamable HTTP servers (no OAuth, no legacy SSE)."""
import json
import os
import queue
import shutil
import subprocess
import threading
import urllib.error
import urllib.request

from extensions import kill_tree, track

PROTOCOL = "2025-06-18"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class McpError(Exception):
    pass


class McpServer:
    def __init__(self, name, spec, cwd):
        self.name, self.spec, self.cwd = name, spec, cwd
        self.proc, self.session, self.tools = None, None, []
        self._id, self._lock, self._waiting = 0, threading.Lock(), {}
        self._stderr = []

    # -- lifecycle -------------------------------------------------------
    def start(self, timeout=60):
        kind = self.spec.get("type") or ("http" if self.spec.get("url") else "stdio")
        if kind == "sse":
            raise McpError("Older SSE servers are not supported. Use the server's HTTP address instead.")
        if kind == "stdio":
            self._spawn()
        elif not str(self.spec.get("url", "")).startswith(("http://", "https://")):
            raise McpError("The server has no valid http(s) url.")
        try:
            self._request("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                         "clientInfo": {"name": "hearth", "version": "1.0"}}, timeout)
            self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
            cursor = None
            while True:
                r = self._request("tools/list", {"cursor": cursor} if cursor else {}, timeout)
                self.tools += r.get("tools") or []
                cursor = r.get("nextCursor")
                if not cursor:
                    break
        except McpError:
            self.stop()
            raise
        return self

    def _spawn(self):
        exe = shutil.which(self.spec.get("command") or "")
        if not exe:
            raise McpError(f"Command not found: {self.spec.get('command')}")
        env = {**os.environ, **{k: str(v) for k, v in (self.spec.get("env") or {}).items()}}
        self.proc = track(subprocess.Popen([exe, *map(str, self.spec.get("args") or [])], cwd=self.cwd, env=env,
                                           stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                           creationflags=NO_WINDOW))
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._drain, daemon=True).start()

    def _drain(self):
        for line in self.proc.stderr:
            self._stderr = (self._stderr + [line.decode("utf-8", "replace").rstrip()])[-8:]

    def _read(self):
        for line in self.proc.stdout:
            try:
                self._dispatch(json.loads(line))
            except ValueError:
                continue  # servers sometimes log to stdout
        with self._lock:
            waiting, self._waiting = self._waiting, {}
        for q in waiting.values():
            q.put({"error": {"message": "The server exited. " + " | ".join(self._stderr[-3:])}})

    def _dispatch(self, msg):
        if "method" in msg:
            if "id" in msg:  # a request from the server
                reply = {"jsonrpc": "2.0", "id": msg["id"]}
                if msg["method"] == "ping":
                    reply["result"] = {}
                else:
                    reply["error"] = {"code": -32601, "message": "Not supported"}
                self._send(reply)
            return
        with self._lock:
            q = self._waiting.pop(msg.get("id"), None)
        if q:
            q.put(msg)

    def stop(self):
        p, self.proc = self.proc, None
        if p:
            kill_tree(p)

    @property
    def alive(self):
        return self.proc.poll() is None if self.proc else bool(self.spec.get("url"))

    # -- transport -------------------------------------------------------
    def _send(self, msg):
        if self.spec.get("url"):
            self._http(msg, 30)
            return
        if not self.proc:
            raise McpError("The server is not running.")
        try:
            with self._lock:
                self.proc.stdin.write(json.dumps(msg).encode() + b"\n")
                self.proc.stdin.flush()
        except OSError as e:
            raise McpError(f"The server stopped: {e}. " + " | ".join(self._stderr[-3:])) from e

    def _http(self, msg, timeout):
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                   "MCP-Protocol-Version": PROTOCOL, **(self.spec.get("headers") or {})}
        if self.session:
            headers["Mcp-Session-Id"] = self.session
        req = urllib.request.Request(self.spec["url"], json.dumps(msg).encode(), headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                self.session = r.headers.get("Mcp-Session-Id") or self.session
                if "id" not in msg or "method" not in msg:
                    return None
                if "event-stream" in (r.headers.get("Content-Type") or ""):
                    data = []
                    for raw in r:
                        line = raw.decode("utf-8", "replace").rstrip("\r\n")
                        if line.startswith("data:"):
                            data.append(line[5:].lstrip())
                        elif not line and data:
                            d = json.loads("\n".join(data))
                            data = []
                            if d.get("id") == msg["id"]:
                                return d
                    raise McpError("The server closed the stream without an answer.")
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code == 401:
                raise McpError("This server needs a sign-in, which Hearth does not support.") from e
            raise McpError(f"HTTP {e.code}") from e
        except (OSError, ValueError) as e:
            raise McpError(str(e)) from e

    def _request(self, method, params, timeout):
        with self._lock:
            self._id += 1
            rid = self._id
            q = self._waiting[rid] = queue.Queue()
        msg = {"jsonrpc": "2.0", "id": rid, "method": method, "params": params}
        try:
            if self.spec.get("url"):
                reply = self._http(msg, timeout)
            else:
                self._send(msg)
                try:
                    reply = q.get(timeout=timeout)
                except queue.Empty:
                    raise McpError(f"No answer to {method} within {timeout}s") from None
        finally:
            with self._lock:
                self._waiting.pop(rid, None)
        if not isinstance(reply, dict):
            raise McpError("Unexpected reply")
        if "error" in reply:
            raise McpError(str((reply["error"] or {}).get("message", reply["error"])))
        return reply.get("result") or {}

    def call(self, tool, args, timeout=180):
        """Returns (text, is_error)."""
        r = self._request("tools/call", {"name": tool, "arguments": args}, timeout)
        parts = []
        for c in r.get("content") or []:
            if c.get("type") == "text":
                parts.append(c.get("text", ""))
            elif c.get("type") == "resource":
                parts.append(str((c.get("resource") or {}).get("text", "[binary resource]")))
            else:
                parts.append(f"[{c.get('type')} content not shown]")
        if not parts and r.get("structuredContent") is not None:
            parts.append(json.dumps(r["structuredContent"]))
        return "\n".join(parts) or "(no output)", bool(r.get("isError"))
