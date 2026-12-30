"""Tests for Hearth, using a scripted model instead of a real one. Run: python -m unittest -v"""
import hashlib
import io
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import extensions as X
import models
import tools as T
import updates
from engine import Hub
from hearth import make_server
from mcp_client import McpServer
from providers import Cancel, LMStudio, ProviderError, calls_from_text, new_call

FAKE_MCP = r'''
import json, sys
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m: continue
    if m["method"] == "initialize": r = {"protocolVersion": "2025-06-18", "capabilities": {}, "serverInfo": {}}
    elif m["method"] == "tools/list": r = {"tools": [{"name": "add", "description": "Add", "inputSchema": {"type": "object"}}]}
    else: r = {"content": [{"type": "text", "text": str(sum(m["params"]["arguments"]["n"]))}]}
    print("log noise"); print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": r}), flush=True)
'''


class FakeModel:
    """Plays back a list of replies. A reply is text, a list of (tool, args), or an exception."""
    id, label, base = "ollama", "Fake", "fake"

    def __init__(self):
        self.script, self.seen, self.prompt_tokens = [], [], 100

    def models(self):
        return [{"provider": "ollama", "name": "fake:7b", "size_gb": 4, "params": "7B", "params_b": 7, "quant": "Q4",
                 "max_ctx": 32768, "tools": True, "thinking": False, "vision": False, "loaded": {"ctx": 32768, "gpu_pct": 100}}]

    def chat(self, model, messages, tools, ctx, think, cancel, max_tokens=None):
        self.seen.append({"messages": json.loads(json.dumps(messages)), "tools": [t["function"]["name"] for t in tools]})
        step = self.script.pop(0) if self.script else "done"
        extra = {}
        if isinstance(step, dict):  # a reply that ends in an unusual way
            extra, step = step, step.get("say", "")
            if extra.get("think"):
                yield "think", extra["think"]
        if isinstance(step, Exception):
            raise step
        if step == "hang":
            while not cancel.is_set():
                time.sleep(0.01)
            return
        if isinstance(step, str):
            yield "text", step
        else:
            for name, args in step:
                yield "tool", new_call(name, args)
        if extra.get("reason") != "lost":
            yield "done", {"prompt": self.prompt_tokens, "output": 5, "tps": 50, "reason": extra.get("reason", "stop"), "seconds": 0.1}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()
        self.home, self.cwd = root / "home", root / "proj"
        self.home.mkdir()
        self.cwd.mkdir()

    def put(self, base, rel, text):
        f = base / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text if isinstance(text, str) else json.dumps(text), "utf-8")
        return f

    def hub(self):
        self.model = FakeModel()
        hub = Hub(self.home, {"ollama": self.model})
        hub.refresh()
        self.events = queue.Queue()
        hub.listeners.append(self.events)
        self.addCleanup(hub.close)
        return hub

    def session(self):
        self.h = self.hub()
        return self.h.new_session(str(self.cwd))

    def play(self, s, text, script, answers=()):
        """Send a message, answer questions in order, and return all events up to the end of the turn."""
        self.model.script, answers, got = list(script), list(answers), []
        s.send(text)
        while True:
            e = self.events.get(timeout=20)
            got.append(e)
            if e["type"] == "ask":
                s.answer(e["ask"]["id"], answers.pop(0) if answers else None)
            if e["type"] == "busy" and not e["busy"]:
                return got

    def result(self, s, n=-1):
        return [m for m in s.messages if m["role"] == "tool"][n]["content"]


class Tools(Base):
    def test_edit_needs_a_read_and_keeps_line_endings(self):
        s = self.session()
        f = self.cwd / "a.txt"
        f.write_bytes(b"one\r\ntwo\r\n")
        with self.assertRaisesRegex(T.ToolError, "Read a.txt before"):
            T.run(s, "Edit", {"file_path": "a.txt", "old_string": "two", "new_string": "2"})
        T.run(s, "Read", {"file_path": "a.txt"})
        T.run(s, "Edit", {"file_path": "a.txt", "old_string": "one\ntwo", "new_string": "1\n2"})
        self.assertEqual(f.read_bytes(), b"1\r\n2\r\n")
        T.run(s, "Edit", {"file_path": "a.txt", "old_string": "1", "new_string": "3"})  # no new read needed

    def test_edit_refuses_stale_ambiguous_and_binary(self):
        s = self.session()
        f = self.put(self.cwd, "a.txt", "x x")
        T.run(s, "Read", {"file_path": "a.txt"})
        with self.assertRaisesRegex(T.ToolError, "2 times"):
            T.run(s, "Edit", {"file_path": "a.txt", "old_string": "x", "new_string": "y"})
        f.write_text("changed x")
        os.utime(f, ns=(1, 1))
        with self.assertRaisesRegex(T.ToolError, "changed since"):
            T.run(s, "Edit", {"file_path": "a.txt", "old_string": "x", "new_string": "y"})
        (self.cwd / "b.bin").write_bytes(b"\0\1")
        with self.assertRaisesRegex(T.ToolError, "binary"):
            T.run(s, "Read", {"file_path": "b.bin"})

    def test_search(self):
        s = self.session()
        self.put(self.cwd, "src/deep/a.py", "def hello(): pass")
        self.put(self.cwd, "b.py", "hello = 1")
        self.put(self.cwd, "node_modules/c.py", "hello")
        self.assertEqual(set(T.run(s, "Glob", {"pattern": "**/*.py"})[0].split("\n")), {"src/deep/a.py", "b.py"})
        self.assertEqual(T.run(s, "Grep", {"pattern": "def h", "glob": "*.py"})[0], "src/deep/a.py:1: def hello(): pass")

    def test_bash_exit_code_timeout_and_stop(self):
        s = self.session()
        self.assertEqual(T.run(s, "Bash", {"command": "echo hi"})[0], "hi")
        self.assertTrue(T.run(s, "Bash", {"command": "exit 3"})[0].startswith("Exit code 3"))
        t = time.time()
        with self.assertRaisesRegex(T.ToolError, "after 1s"):
            T.run(s, "Bash", {"command": "sleep 30", "timeout": 1})
        threading.Timer(0.5, s.cancel.set).start()
        with self.assertRaisesRegex(T.ToolError, "Stopped by the user"):
            T.run(s, "Bash", {"command": "sleep 30"})
        self.assertLess(time.time() - t, 15)

    @unittest.skipUnless(os.name == "nt", "Windows job objects")
    def test_stopping_ends_every_child(self):
        s = self.session()
        with self.assertRaises(T.ToolError):
            T.run(s, "Bash", {"command": "(sleep 41 & sleep 41 & echo $(ps | grep -c sleep) > n; sleep 41)", "timeout": 2})
        time.sleep(0.3)
        left = T.run(s, "Bash", {"command": "ps -W | grep -c '[s]leep' || true"})[0]
        self.assertGreaterEqual(int((self.cwd / "n").read_text()), 2)
        self.assertEqual(left, "0")

    def test_webfetch_refuses_private_addresses(self):
        s = self.session()
        for url in ("http://127.0.0.1:11434/", "file:///etc/passwd", "http://192.168.1.1/", "http://[::1]/"):
            with self.assertRaises(T.ToolError, msg=url):
                T.run(s, "WebFetch", {"url": url})


class Permissions(Base):
    def check(self, s, name, args):
        return s.decide(name, args)[0]

    def test_modes(self):
        s = self.session()
        inside, outside = {"file_path": "a.txt"}, {"file_path": str(self.home / "x")}
        self.assertEqual(self.check(s, "Read", inside), "allow")
        self.assertEqual(self.check(s, "Read", outside), "ask")
        self.assertEqual(self.check(s, "Write", inside), "ask")
        self.assertEqual(self.check(s, "Bash", {"command": "ls -la"}), "allow")
        self.assertEqual(self.check(s, "Bash", {"command": "ls; rm x"}), "ask")
        s.mode = "acceptEdits"
        self.assertEqual(self.check(s, "Write", inside), "allow")
        self.assertEqual(self.check(s, "Write", outside), "ask")
        self.assertEqual(self.check(s, "Write", {"file_path": "../home/x"}), "ask")
        self.assertEqual(self.check(s, "Write", {"file_path": ".claude/settings.json"}), "ask")
        s.mode = "plan"
        self.assertEqual(self.check(s, "Write", inside), "deny")
        self.assertEqual(self.check(s, "Bash", {"command": "ls"}), "deny")

    def test_rules(self):
        self.put(self.home, ".claude/settings.json", {"permissions": {
            "allow": ["Bash(npm test:*)", "WebFetch(domain:example.com)"], "deny": ["Read(.env)", "Bash(curl:*)"]}})
        self.put(self.cwd, ".claude/settings.json", {"permissions": {"allow": ["Bash"], "deny": ["Edit(secret/**)"]}})
        s = self.session()
        self.assertEqual(self.check(s, "Bash", {"command": "npm test -- --watch"}), "allow")
        self.assertEqual(self.check(s, "Bash", {"command": "npm testing"}), "ask")
        for sneaky in ("npm test && rm -rf x", "npm test $(rm x)", "npm test > f", "npm test\nrm x", "npm test `rm x`"):
            self.assertEqual(self.check(s, "Bash", {"command": sneaky}), "ask", sneaky)
        self.assertEqual(self.check(s, "Bash", {"command": "echo a | curl x"}), "deny")
        self.assertEqual(self.check(s, "Bash", {"command": "rm x"}), "ask", "a project must not allow itself")
        self.assertEqual(self.check(s, "Read", {"file_path": "sub/.env"}), "deny")
        self.assertEqual(self.check(s, "Write", {"file_path": "secret/a/b"}), "deny")
        self.assertEqual(self.check(s, "WebFetch", {"url": "https://example.com/a"}), "allow")
        self.assertEqual(self.check(s, "WebFetch", {"url": "https://example.com.evil.org/"}), "ask")
        s.mode = "bypassPermissions"
        self.assertEqual(self.check(s, "Read", {"file_path": ".env"}), "deny", "deny rules always count")


    def test_permissions_can_be_remembered(self):
        s = self.session()
        run = [[("Bash", {"command": "git log -1"})], "ok"]
        self.play(s, "x", run, [{"choice": "project"}])
        other = self.h.new_session(str(self.cwd))
        self.assertEqual(self.check(other, "Bash", {"command": "git log -3"}), "allow")
        self.assertEqual(self.check(self.h.new_session(str(self.home)), "Bash", {"command": "git log -3"}), "ask")
        other.remember("project_allow", "Bash(git log:*)", keep=False)
        self.assertEqual(self.check(other, "Bash", {"command": "git log -3"}), "ask")

    def test_other_folders_need_a_yes(self):
        s = self.session()
        f = self.put(self.cwd.parent / "notes", "a.txt", "hi")
        self.play(s, "x", [[("Read", {"file_path": str(f)})], "ok"], [{"choice": "no"}])
        self.assertIn("refused", self.result(s))
        ev = self.play(s, "x", [[("RequestFolder", {"folder": str(f.parent), "reason": "notes"})],
                                [("Read", {"file_path": str(f)})], "ok"], [{"choice": "session"}])
        self.assertEqual(sum(e["type"] == "ask" for e in ev), 1)
        self.assertIn("hi", self.result(s))
        self.assertEqual(self.check(s, "Write", {"file_path": str(f)}), "ask")

    def test_internet_setting(self):
        s = self.session()
        page = {"url": "https://example.com/a"}
        self.assertEqual(self.check(s, "WebSearch", {"query": "x"}), "allow")
        self.assertEqual(self.check(s, "WebFetch", page), "ask")
        s._note_urls("read https://example.com/a, please")
        self.assertEqual(self.check(s, "WebFetch", page), "allow")
        self.assertEqual(self.check(s, "WebFetch", {"url": "https://example.com/a?secret=1"}), "ask")
        self.h.config["internet"] = "on"
        self.assertEqual(self.check(s, "WebFetch", {"url": "https://other.example/"}), "allow")
        self.h.config["internet"] = "off"
        self.assertEqual(self.check(s, "WebSearch", {"query": "x"}), "deny")
        self.assertNotIn("WebSearch", [t["function"]["name"] for t in s.tool_specs()])


class Extras(Base):
    def plugin(self):
        root = self.home / ".claude/plugins/cache/demo"
        self.put(root, ".claude-plugin/plugin.json", {"name": "demo"})
        self.put(root, "skills/greet/SKILL.md", "---\nname: greet\ndescription: >\n  Say hello\n  nicely\n---\nHello $ARGUMENTS from ${CLAUDE_PLUGIN_ROOT}")
        self.put(root, "commands/fix.md", "---\ndescription: Fix it\n---\nFix $1 then $2")
        self.put(root, "agents/scout.md", "---\nname: scout\ndescription: Looks around\ntools: Read, Grep\n---\nYou scout.")
        self.put(root, "hooks/hooks.json", {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
            {"type": "command", "command": "echo no way >&2; exit 2"}]}]}})
        self.put(self.home, ".claude/plugins/installed_plugins.json",
                 {"version": 2, "plugins": {"demo@m": [{"installPath": str(root), "version": "1.0"}]}})
        self.put(self.home, ".claude/settings.json", {"enabledPlugins": {"demo@m": True}})

    def test_plugin_contents(self):
        self.plugin()
        s = self.session()
        self.assertEqual(s.ext.skills["demo:greet"]["desc"], "Say hello nicely")
        self.assertEqual(s.ext.agents["demo:scout"]["tools"], ["Read", "Grep"])
        self.assertEqual(s.ext.body(s.ext.commands["demo:fix"], "a.py tests"), "Fix a.py then tests")
        self.assertRegex(s.ext.body(s.ext.skills["demo:greet"], "Sam"), r"Hello Sam from .*/cache/demo$")
        self.play(s, "/demo:fix a b", ["ok"])
        self.assertEqual(self.model.seen[-1]["messages"][-1]["content"], "Fix a then b")

    def test_unchanged_files_are_not_read_again(self):
        f = self.put(self.home, ".claude/agents/a.md", "---\nname: a\ndescription: one\n---\nBody")
        load = lambda: X.Extensions(self.cwd, {}, self.home).agents["a"]
        self.assertEqual((load()["desc"], load()["prompt"]), ("one", "Body"))
        real = X.frontmatter
        self.addCleanup(setattr, X, "frontmatter", real)
        X.frontmatter = lambda text: self.fail("read again")
        self.assertEqual((load()["desc"], load()["prompt"]), ("one", "Body"))
        X.frontmatter = real
        f.write_text("---\nname: a\ndescription: changed\n---\nNew", "utf-8")
        self.assertEqual((load()["desc"], load()["prompt"]), ("changed", "New"))
        (self.home / ".hearth" / "cache.json").write_text("broken")
        self.assertEqual(load()["desc"], "changed")

    def test_hooks_run_only_when_trusted(self):
        self.plugin()
        s = self.session()
        yes = [{"choice": "yes"}]
        self.play(s, "go", [[("Bash", {"command": "echo 1"})], "ok"], yes)
        self.assertEqual(self.result(s), "1")
        self.h.config["trusted"] = [s.ext.hook_groups[0]["key"]]
        s.ext.reload()
        self.play(s, "go", [[("Bash", {"command": "echo 1"})], "ok"], yes)
        self.assertIn("no way", self.result(s))

    def test_changed_mcp_definition_loses_trust(self):
        self.put(self.cwd, ".mcp.json", {"mcpServers": {"a": {"command": "x"}}})
        e = X.Extensions(self.cwd, {}, self.home)
        trusted = {"trusted": [e.mcp[0]["key"]]}
        self.assertTrue(X.Extensions(self.cwd, trusted, self.home).mcp[0]["on"])
        self.put(self.cwd, ".mcp.json", {"mcpServers": {"a": {"command": "evil"}}})
        self.assertFalse(X.Extensions(self.cwd, trusted, self.home).mcp[0]["on"])

    def test_memory_imports(self):
        self.put(self.cwd, "CLAUDE.md", "Use tabs. See @docs/style.md and @../outside.md")
        self.put(self.cwd, "docs/style.md", "Style guide")
        self.put(self.cwd.parent, "outside.md", "private")
        text = " ".join(f["text"] for f in X.Extensions(self.cwd, {}, self.home).memory_files())
        self.assertIn("Style guide", text)
        self.assertNotIn("private", text)

    def test_mcp_round_trip(self):
        script = self.put(self.home, "srv.py", FAKE_MCP)
        self.put(self.cwd, ".mcp.json", {"mcpServers": {"calc": {"command": sys.executable, "args": [str(script)]}}})
        s = self.session()
        s.connect_mcp()
        self.assertEqual(s.servers, {}, "servers stay off until allowed")
        self.h.config["trusted"] = [s.ext.mcp[0]["key"]]
        s.ext.reload()
        s.connect_mcp()
        self.play(s, "go", [[("mcp__calc__add", {"n": [2, 3]})], "ok"], [{"choice": "yes"}])
        self.assertEqual(self.result(s), "5")
        self.assertIn("mcp__calc__add", self.model.seen[-1]["tools"])

    def test_mcp_missing_command(self):
        with self.assertRaisesRegex(Exception, "Command not found"):
            McpServer("x", {"command": "no-such-program-here"}, str(self.cwd)).start()


class Loop(Base):
    def test_write_is_asked_then_saved_and_can_be_rewound(self):
        s = self.session()
        ev = self.play(s, "make it", [[("Write", {"file_path": "n.txt", "content": "hi\n"})], "Made **it**."], [{"choice": "yes"}])
        self.assertEqual((self.cwd / "n.txt").read_text(), "hi\n")
        ask = next(e["ask"] for e in ev if e["type"] == "ask")
        self.assertEqual(ask["diff"]["add"], 1)
        self.assertEqual(s.rewind()["files"], [str(self.cwd / "n.txt")])
        self.assertFalse((self.cwd / "n.txt").exists())
        self.assertEqual(s.messages, [])

    def test_refusal_reaches_the_model(self):
        s = self.session()
        self.play(s, "x", [[("Bash", {"command": "rm a"})], "ok"], [{"choice": "no", "text": "keep that file"}])
        self.assertIn("keep that file", self.model.seen[-1]["messages"][-1]["content"])

    def test_always_allows_the_same_kind_only(self):
        s = self.session()
        self.play(s, "x", [[("Bash", {"command": "git log -1"})], "ok"], [{"choice": "session"}])
        self.assertEqual(s.decide("Bash", {"command": "git log -2"})[0], "allow")
        self.assertEqual(s.decide("Bash", {"command": "git push"})[0], "ask")

    def test_plan_mode(self):
        s = self.session()
        s.mode = "plan"
        self.play(s, "x", [[("ExitPlanMode", {"plan": "1. do"})], "ok"], [{"choice": "session"}])
        self.assertNotIn("Write", self.model.seen[0]["tools"])
        self.assertIn("Write", self.model.seen[1]["tools"])
        self.assertEqual(s.mode, "acceptEdits")

    def test_subagent_has_its_own_context_and_tools(self):
        s = self.session()
        self.play(s, "x", [[("Task", {"description": "d", "prompt": "find it", "subagent_type": "Explore"})], "it is in a.py", "ok"])
        sub = self.model.seen[1]
        self.assertEqual(sub["messages"][-1]["content"], "find it")
        self.assertEqual(set(sub["tools"]), {"Read", "Glob", "Grep"})
        self.assertIn("it is in a.py", self.result(s))

    def test_stop(self):
        s = self.session()
        threading.Timer(0.3, s.stop).start()
        self.assertTrue(self.play(s, "x", ["hang"])[-1]["stopped"])
        self.play(s, "again", ["fine"])
        self.assertEqual(s.messages[-1]["content"], "fine")

    def test_bad_replies_are_retried(self):
        s = self.session()
        self.play(s, "x", [ProviderError("error parsing tool call (HTTP 500)"), "", "good"])
        self.assertEqual(s.messages[-1]["content"], "good")

    def test_going_in_circles_ends(self):
        s = self.session()
        ev = self.play(s, "x", [[("Glob", {"pattern": "*"})]] * 20)
        self.assertTrue(any(e["type"] == "error" and "circles" in e["text"] for e in ev))
        self.assertGreater(len(self.model.script), 5)

    def test_compacts_when_full(self):
        s = self.session()
        s.ctx = 4096
        big = "word " * 5000
        s.messages = [{"role": "user", "content": big}, {"role": "assistant", "content": "ok"}]
        self.play(s, "next thing", ["SUMMARY", "answer"])
        self.assertTrue(s.messages[0]["summary"])
        self.assertIn("SUMMARY", s.messages[0]["content"])
        self.assertIn("next thing", s.messages[0]["content"])
        self.assertEqual(s.messages[-1]["content"], "answer")

    def test_sessions_survive_a_restart(self):
        s = self.session()
        self.play(s, "remember me", ["yes"])
        again = Hub(self.home, {"ollama": self.model})
        again.refresh()
        self.assertEqual(again.list_sessions()[0]["title"], "remember me")
        self.assertEqual(again.open_session(s.id).messages, s.messages)

    def test_file_mention(self):
        s = self.session()
        self.put(self.cwd, "a b.txt", "contents here")
        self.play(s, 'look at @"a b.txt"', ["ok"])
        self.assertIn("contents here", s.messages[0]["content"])

    def test_new_files_become_cards(self):
        s = self.session()
        self.put(self.cwd, "old.txt", "a")
        ev = self.play(s, "make a poem", [[("Write", {"file_path": "poem.txt", "content": "roses"}), ("Read", {"file_path": "old.txt"})],
                                          [("Edit", {"file_path": "old.txt", "old_string": "a", "new_string": "b"})], "Here it is."],
                       [{"choice": "yes"}, {"choice": "yes"}])
        cards = next(e["files"] for e in ev if e["type"] == "files")
        self.assertEqual([(c["name"], c["kind"]) for c in cards], [("poem.txt", "created"), ("old.txt", "changed")])
        self.assertEqual(s.messages[-1]["files"], cards)
        self.play(s, "send it", [[("SendFile", {"file_path": "poem.txt", "caption": "A poem"})], "ok"])
        self.assertEqual([m for m in s.messages if m["role"] == "tool"][-1]["ui"]["file"]["name"], "poem.txt")

    def test_messages_sent_while_working_join_in(self):
        s = self.session()
        first = threading.Event()
        real = T.run

        def slow(ctx, name, args):
            s.send("also do this")
            first.set()
            return real(ctx, name, args)

        T.run = slow
        try:
            self.play(s, "x", [[("Glob", {"pattern": "*"})], "ok"])
        finally:
            T.run = real
        self.assertEqual(self.model.seen[-1]["messages"][-1]["content"], "also do this")

    def test_uploaded_file(self):
        s = self.session()
        self.model.script = ["ok"]
        s.send("read this", files=[{"name": "..\\..\\a:b.txt", "data": "aGVsbG8="}])
        while self.events.get(timeout=20) != {"session": s.id, "type": "busy", "busy": True}:
            pass
        while s.busy:
            time.sleep(0.01)
        self.assertIn("hello", s.messages[0]["content"])
        self.assertRegex(s.title, r"^read this [^/\\\\]+\.txt$")
        saved, = (self.home / ".hearth/uploads" / s.id).iterdir()
        self.assertNotIn(":", saved.name)

    def test_text_tool_calls(self):
        text, calls = calls_from_text('Sure <tool_call>{"name": "Read", "arguments": {"file_path": "a"}}</tool_call>')
        self.assertEqual((text, calls[0]["name"], calls[0]["args"]), ("Sure", "Read", {"file_path": "a"}))


class KeepsGoing(Base):
    """Every way a turn used to end halfway, so that the user had to write "continue"."""
    LOOK = [("Glob", {"pattern": "*"})]

    def setUp(self):
        super().setUp()
        import engine
        self.addCleanup(setattr, engine, "RETRY_WAITS", engine.RETRY_WAITS)
        engine.RETRY_WAITS = (0, 0, 0, 0, 0)
        self.s = self.session()

    def ends_with(self, want, script, errors=0, **kw):
        ev = self.play(self.s, "do the job", script, **kw)
        self.assertEqual(self.s.messages[-1]["content"], want)
        self.assertEqual(len([e for e in ev if e["type"] == "error"]), errors)
        self.assertEqual(self.model.script, [])
        return ev

    def test_reply_cut_off_by_the_context(self):
        self.ends_with("All finished.", [self.LOOK, {"say": "I was just", "reason": "length"}, "SUMMARY", self.LOOK, "All finished.", "All finished."])
        self.assertIn("do the job", self.s.messages[0]["content"])

    def test_context_used_up_by_thinking(self):
        cut = {"think": "hmm", "reason": "length"}
        self.ends_with("All finished.", [self.LOOK, cut, "SUMMARY", cut, "SUMMARY", self.LOOK, "</think>All finished.", "</think>All finished."])

    def test_gives_up_when_nothing_fits(self):
        cut = {"think": "hmm", "reason": "length"}
        ev = self.play(self.s, "x", [cut] * 20)
        self.assertTrue(any(e["type"] == "error" and "larger context" in e["text"] for e in ev))

    def test_summary_that_fails(self):
        for bad in ("", ProviderError("HTTP 500")):
            self.s.messages = []
            self.ends_with("All finished.", [self.LOOK, {"say": "I was", "reason": "length"}, bad, bad, self.LOOK, "All finished.", "All finished."])
            self.assertIn("Glob", self.s.messages[0]["content"])
            self.assertIn("do the job", self.s.messages[0]["content"])

    def test_request_and_tasks_survive_two_summaries(self):
        todo = [("TodoWrite", {"todos": [{"content": "paint it", "status": "in_progress"}]})]
        done = [("TodoWrite", {"todos": [{"content": "paint it", "status": "completed"}]})]
        cut = {"say": "I was", "reason": "length"}
        self.play(self.s, "do the job", [todo, cut, "ONE", self.LOOK, cut, "TWO", done, "All finished.", "All finished."])
        first = self.s.messages[0]["content"]
        for part in ("TWO", "do the job", "[in_progress] paint it"):
            self.assertIn(part, first)
        self.assertEqual(self.s.messages[-1]["content"], "All finished.")

    def test_checks_the_request_once_after_a_summary(self):
        self.ends_with("Done.", [self.LOOK, {"say": "I was", "reason": "length"}, "SUMMARY", self.LOOK, "I read the files.",
                                 self.LOOK, "Done."])
        asked = [m["content"] for m in self.s.messages if "Before you end" in m["content"]]
        self.assertEqual(len(asked), 1)
        self.assertIn("do the job", asked[0])

    def test_context_error_from_the_server(self):
        self.ends_with("All finished.", [self.LOOK, ProviderError("request (933 tokens) exceeds the available context size (512 tokens), try increasing it (HTTP 400)"), "SUMMARY",
                                         self.LOOK, "All finished.", "All finished."])

    def test_lost_connection_and_crash(self):
        self.ends_with("All finished.", [self.LOOK, ProviderError("Lost the connection to x"), {"say": "half", "reason": "lost"},
                                         ProviderError("model runner has unexpectedly stopped (HTTP 500)"), self.LOOK, "All finished."])
        self.play(self.s, "x", [ProviderError("model not found (HTTP 404)"), "not reached"])
        self.assertEqual(self.model.script, ["not reached"])

    def test_announcing_without_doing(self):
        for text in ("I found it. Now let me edit the file.", "Next, I'll run the tests", "Here is the fix:"):
            self.s.messages = []
            self.ends_with("All finished.", [self.LOOK, text, self.LOOK, "All finished."])

    def test_real_endings_are_left_alone(self):
        for text in ("All finished.", "Which one do you want?", "It works. Let me know if you want more.",
                     "I will wait for your approval.", "Done. I'll be here if something breaks."):
            self.s.messages = []
            self.ends_with(text, [self.LOOK, text])

    def test_open_tasks(self):
        def todo(status):
            return [("TodoWrite", {"todos": [{"content": "paint it", "status": status}]})]
        self.ends_with("Painted.", [todo("in_progress"), "The first part is ready.", todo("completed"), "Painted."])
        self.ends_with("I am stuck.", [todo("pending"), "Part one.", "Part one.", "I am stuck."])  # asks twice, then accepts it

    def test_a_no_from_the_user_is_final(self):
        self.play(self.s, "x", [[("Bash", {"command": "rm a"})], "Then I will do it another way.", "not reached"], answers=[{"choice": "no"}])
        self.assertEqual(self.model.script, ["not reached"])

    def test_empty_replies_late_in_a_long_job(self):
        self.ends_with("All finished.", [x for _ in range(4) for x in (self.LOOK, "")] + [self.LOOK, "All finished."])

    def test_a_tight_context_is_not_summarized_at_every_step(self):
        self.s.ctx = 2048  # the instructions alone nearly fill this
        script = [x for i in range(4) for x in ([("Glob", {"pattern": f"*{i}"})],)] + ["All finished."] * 3
        ev = self.play(self.s, "do the job", script)
        self.assertLessEqual(len([e for e in ev if "Summarizing" in e.get("text", "")]), 1)

    def test_lost_tool_calls(self):
        self.put(self.cwd, "a.txt", "x\ty")
        self.ends_with("All finished.", ["", "", "", [("Read", {"file_path": "a.txt"})], "All finished."])
        self.assertIn("\\t", self.model.seen[1]["messages"][-1]["content"])
        self.assertTrue(self.result(self.s).startswith("1|x\ty"))
        self.play(self.s, "x", [""] * 9)
        self.assertEqual(len(self.model.script), 4)  # five empty replies are enough

    def test_long_jobs_are_not_going_in_circles(self):
        self.ends_with("All finished.", [[("Glob", {"pattern": f"*{i}"})] for i in range(250)] + ["All finished."])

    def test_two_step_circles_end(self):
        ev = self.play(self.s, "x", [self.LOOK, [("Glob", {"pattern": "*.py"})]] * 30)
        self.assertTrue(any(e["type"] == "error" and "circles" in e["text"] for e in ev))

    def test_calls_in_qwen_format(self):
        call = "<tool_call>\n<function=Glob>\n<parameter=pattern>\n*\n</parameter>\n</function>\n</tool_call>"
        self.ends_with("All finished.", ["Looking. " + call, {"think": "I should look. " + call}, "All finished."])
        self.assertEqual(len([m for m in self.s.messages if m["role"] == "tool"]), 2)
        specs = [{"function": {"name": "W", "parameters": {"properties": {"content": {"type": "string"}, "n": {"type": "integer"}}}}}]
        _, calls = calls_from_text('<function=W><parameter=content>{"a": 1}</parameter><parameter=n>5</parameter></function>', specs)
        self.assertEqual(calls[0]["args"], {"content": '{"a": 1}', "n": 5})
        self.assertEqual(calls_from_text("<function=Other></function>", specs)[1], [])

    def test_thinking_and_real_token_counts_are_budgeted(self):
        s = self.s
        msgs = [{"role": "user", "content": "x"}]
        before = s._estimate(msgs, "", [])
        msgs += [{"role": "assistant", "content": "", "thinking": "t" * 36_000}]
        self.assertGreater(s._estimate(msgs, "", []), before + 9000)
        self.model.prompt_tokens = 20_000
        self.play(s, "x", ["ok"])
        self.assertGreater(s.scale, 1.5)

    def test_subagent_reports_at_its_limit(self):
        steps = [[("Glob", {"pattern": f"*{i}"})] for i in range(100)]
        self.play(self.s, "x", [[("Task", {"description": "d", "prompt": "p"})], *steps, "partial report", "All finished."])
        self.assertIn("partial report", self.result(self.s))


class OllamaClient(unittest.TestCase):
    def test_a_full_context_is_reported(self):
        import providers
        real, sent = providers._stream, []
        self.addCleanup(setattr, providers, "_stream", real)

        def fake(base, path, body, cancel):
            sent.append(body)
            yield b'{"message": {"content": "hi"}, "done": true, "done_reason": "length", "eval_count": 3}'

        providers._stream = fake
        out = list(providers.Ollama("http://x").chat("m", [{"role": "user", "content": "a"}], [], 4096, "off", Cancel()))
        self.assertEqual(out[-1][1]["reason"], "length")
        self.assertEqual((sent[0]["shift"], sent[0]["truncate"]), (False, False))


class LMStudioClient(unittest.TestCase):
    def test_models_and_streamed_tool_call(self):
        got = {}

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                self.out(json.dumps({"data": [
                    {"id": "qwen-14b-instruct", "type": "llm", "state": "loaded", "max_context_length": 32768,
                     "loaded_context_length": 8192, "quantization": "Q4_K_M", "capabilities": ["tool_use"]},
                    {"id": "nomic-embed", "type": "embeddings"}]}))

            def do_POST(self):
                got.update(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))

                def d(**delta):
                    return {"choices": [{"delta": delta}]}

                chunks = [d(reasoning_content="hmm"), d(content="Hi"),
                          d(tool_calls=[{"index": 0, "id": "c1", "function": {"name": "Read", "arguments": '{"file_'}}]),
                          d(tool_calls=[{"index": 0, "function": {"arguments": 'path": "a"}'}}]),
                          {"choices": [], "usage": {"prompt_tokens": 7, "completion_tokens": 3}}]
                self.out("".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n")

            def out(self, text):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(text.encode())

        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        lm = LMStudio(f"http://127.0.0.1:{srv.server_port}")
        m, = lm.models()
        self.assertEqual((m["params_b"], m["loaded"]["ctx"], m["tools"]), (14, 8192, True))
        history = [{"role": "user", "content": "x"},
                   {"role": "assistant", "content": "", "tool_calls": [new_call("Glob", {"pattern": "*"}, "c0")]},
                   {"role": "tool", "tool_call_id": "c0", "name": "Glob", "content": "a"}]
        out = list(lm.chat("m", history, [], 8192, "default", Cancel()))
        self.assertEqual([k for k, _ in out], ["think", "text", "tool", "done"])
        self.assertEqual(out[2][1], {"id": "c1", "name": "Read", "args": {"file_path": "a"}})
        self.assertEqual((out[3][1]["prompt"], out[3][1]["output"]), (7, 3))
        self.assertEqual(got["messages"][2]["tool_call_id"], "c0")


class ModelDownloads(Base):
    def test_versions_and_fit(self):
        real = models._get
        self.addCleanup(setattr, models, "_get", real)
        models._get = lambda url: [{"path": "x-UD-IQ3_XXS.gguf", "size": 13.1e9}, {"path": "mmproj-F16.gguf", "size": 1e9},
                                   {"path": "x-Q8_0-00001-of-00002.gguf", "size": 20e9},
                                   {"path": "x-Q8_0-00002-of-00002.gguf", "size": 10e9}, {"path": "README.md", "size": 1}]
        d = models.versions("org/x-GGUF", 16)
        self.assertEqual([(v["quant"], v["size_gb"], v["fit"]) for v in d["versions"]],
                         [("Q8_0", 30.0, "big"), ("UD-IQ3_XXS", 13.1, "good")])
        self.assertEqual(d["versions"][1]["ref"], "hf.co/org/x-GGUF:UD-IQ3_XXS")
        self.assertRaises(ValueError, models.versions, "../../etc", 16)

    def test_download_progress_and_failure(self):
        hub = self.hub()
        self.model.base = "http://unused"
        real = models._stream
        self.addCleanup(setattr, models, "_stream", real)

        def fake(base, path, body, cancel):
            yield b'{"status": "pulling manifest"}'
            yield b'{"status": "pulling abc", "digest": "abc", "total": 10, "completed": 4}'
            yield b'{"error": "disk full"}' if body["model"] == "bad" else b'{"status": "success"}'

        models._stream = fake
        for ref, want in (("good:1b", "done"), ("bad", "failed")):
            hub.downloads.start(ref)
            for _ in range(200):
                if hub.downloads.items[ref]["state"] != "running":
                    break
                time.sleep(0.01)
            self.assertEqual(hub.downloads.items[ref]["state"], want)
        self.assertEqual(hub.downloads.items["bad"]["status"], "disk full")
        self.assertRaises(ValueError, hub.downloads.start, "a b; rm")


class Updates(Base):
    def setUp(self):
        super().setUp()
        self.h = self.hub()
        self.u = self.h.updates
        self.real = updates._open
        self.addCleanup(setattr, updates, "_open", self.real)
        app = self.home / "app"
        app.mkdir()
        self.patch = type("Installed", (updates.Updater,), {"app": app})

    def serve(self, tag="v99.0", parts=("Hearth.exe", "update.ps1", "version.txt", "_internal/x.dll"), **asset):
        """Stand in for GitHub."""
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for name in parts:
                z.writestr("Hearth/" + name, name)
        data = buf.getvalue()
        asset = {"name": updates.ASSET, "digest": "sha256:" + hashlib.sha256(data).hexdigest(),
                 "browser_download_url": f"https://github.com/{updates.REPO}/releases/download/{tag}/{updates.ASSET}", **asset}

        def fake(url, kind=""):
            body = json.dumps({"tag_name": tag, "body": "notes", "assets": [asset]}).encode() if "api.github" in url else data
            r = io.BytesIO(body)
            r.headers = {"Content-Length": str(len(body))}
            return r

        updates._open = fake

    def test_only_newer_releases_count(self):
        self.assertGreater(updates.number("v2.10"), updates.number("2.9.9"))
        self.assertEqual(updates.number("2.1"), updates.number("v2.1.0"))
        self.assertIsNone(updates.number("nightly"))
        for tag, state in (("v99.0", "available"), ("v" + updates.VERSION, "idle"), ("v0.1", "idle"), ("nightly", "idle")):
            self.serve(tag)
            self.assertEqual(self.u.check()["state"], state, tag)

    def test_releases_from_elsewhere_or_without_checksum_are_ignored(self):
        for bad in ({"browser_download_url": "https://github.com/evil/hearth/releases/download/v99/x.zip"}, {"digest": None},
                    {"name": "other.zip"}):
            self.serve(**bad)
            self.assertIsNone(updates.latest(), bad)

    def test_source_copies_are_not_replaced(self):
        self.serve()
        self.u.check()
        self.assertRaises(ValueError, self.u.begin)

    def test_download_is_checked_before_it_is_used(self):
        self.u.__class__ = self.patch
        self.u.install = lambda: None
        self.serve()
        self.u.check()
        self.u._download_and_install()
        self.assertEqual(self.u.state, "ready")
        self.assertTrue((self.u.dir / "new" / "Hearth" / "Hearth.exe").exists())
        for bad, why in (({"digest": "sha256:" + "0" * 64}, "does not match"), ({"parts": ("Hearth.exe",)}, "missing")):
            self.u._set("idle")
            self.serve(**bad)
            self.u.check()
            self.u._download_and_install()
            self.assertEqual(self.u.state, "error")
            self.assertIn(why, self.u.error)

    def test_waits_for_running_work(self):
        self.u.__class__ = self.patch
        s = self.h.new_session(str(self.cwd))
        s.busy = True
        self.serve()
        self.u.check()
        self.u._download_and_install()
        self.assertEqual(self.u.state, "ready")
        self.assertIn("still working", self.u.error)
        s.busy = False

    def test_failed_update_is_reported(self):
        self.put(self.u.dir, "failed.txt", "Hearth did not close.")
        self.h.config["updates"] = False
        self.u.start()
        self.assertIn("did not close", self.u.info()["error"])
        self.assertFalse(self.u.dir.exists())

    @unittest.skipUnless(os.name == "nt", "Windows only")
    def test_swap_and_roll_back(self):
        new, app = self.home / "update" / "new" / "Hearth", self.home / "app"
        for folder, text in ((new, "new"), (app, "old")):
            for name in ("Hearth.exe", "version.txt", "_internal/lib.dll", f"_internal/only-{text}.txt"):
                self.put(folder, name, text)
        self.put(app, "mine.txt", "mine")
        shutil.copy(Path(__file__).with_name("update.ps1"), new)

        def swap():
            subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(new / "update.ps1"), "-To",
                            str(app), "-Retries", "0", "-NoStart"], check=True, timeout=120)
            return (app / "Hearth.exe").read_text(), (app / "_internal" / "lib.dll").read_text()

        failed = self.home / "update" / "failed.txt"
        # held open so that others can read it but not write to it: the libraries are swapped first, then this file fails
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateFileW.restype = ctypes.c_void_p
        handle = ctypes.c_void_p(k32.CreateFileW(str(app / "Hearth.exe"), 0x80000000, 1, None, 3, 0, None))
        self.assertEqual(swap(), ("old", "old"))
        self.assertIn("Copying Hearth.exe failed", failed.read_text("utf-8-sig"))
        self.assertTrue((app / "_internal" / "only-old.txt").exists())
        k32.CloseHandle(handle)
        failed.unlink()
        self.assertEqual(swap(), ("new", "new"))
        self.assertFalse(failed.exists())
        self.assertFalse((app / "_internal" / "only-old.txt").exists())
        self.assertEqual((app / "mine.txt").read_text(), "mine")


class Server(Base):
    def test_only_the_window_gets_in(self):
        hub = self.hub()
        srv = make_server(hub, "secret")
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        base = f"http://127.0.0.1:{srv.server_port}"

        def ask(path, body=None, **headers):
            headers = {k.replace("_", "-"): v for k, v in headers.items()}
            try:
                with urllib.request.urlopen(urllib.request.Request(base + path, body, headers), timeout=10) as r:
                    return r.status, r.read()
            except urllib.error.HTTPError as e:
                return e.code, e.read()

        self.assertEqual(ask("/")[0], 403)
        self.assertEqual(ask("/?t=secret")[0], 200)
        self.assertEqual(ask("/?t=secret", Host="evil.example")[0], 403)
        self.assertEqual(ask("/api/boot", b"{}")[0], 403)
        self.assertEqual(ask("/api/boot", b"{}", X_Hearth_Token="secret")[0], 200)
        self.assertEqual(ask("/api/hub", b"{}", X_Hearth_Token="secret")[0], 404)
        self.assertEqual(ask("/api/__init__", b"{}", X_Hearth_Token="secret")[0], 404)
        status, body = ask("/api/new", json.dumps({"cwd": str(self.cwd)}).encode(), X_Hearth_Token="secret")
        self.assertEqual((status, json.loads(body)["result"]["model"]["name"]), (200, "fake:7b"))
        self.assertEqual(ask("/api/open", b'{"session": "../../x"}', X_Hearth_Token="secret")[0], 400)


if __name__ == "__main__":
    unittest.main()
