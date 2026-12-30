"""Claude Code extras: plugins, skills, commands, agents, hooks, MCP config, rulesets.

Everything is read from the places Claude Code uses, and nothing there is modified.
Things that run code by themselves (hooks, MCP servers) stay off until switched on in Hearth.
The switch is tied to the exact definition, so a changed hook or server has to be approved again.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
HOOK_EVENTS = {"PreToolUse", "PostToolUse", "PostToolUseFailure", "UserPromptSubmit", "SessionStart", "Stop",
               "SubagentStop", "PreCompact", "SessionEnd"}

RULESETS = {
    "small": ("Small model (9B or less)", """\
- Do one small step at a time: call one tool, read the result, then choose the next step.
- Before editing a file, Read it. Copy old_string exactly from what you read.
- Never guess a path, function name or command output. Look it up.
- Keep a TodoWrite list for anything with more than two steps, and finish each item before the next.
- After a change, run the project's tests or the program, and read the output before saying it works."""),
    "standard": ("Standard model (10B to 40B)", """\
- For work with several steps, write a short TodoWrite list first and keep it current.
- Read a file before editing it, and copy old_string exactly, whitespace included.
- When you need several independent lookups, call those tools together.
- After a change, run the relevant tests or the program and fix what fails before finishing.
- If the same approach fails twice, stop, read the error again and try something different."""),
    "large": ("Large model (over 40B)", """\
- Plan multi-step work with TodoWrite, run independent lookups in parallel, and verify changes before finishing."""),
}


def read_text(path, limit=400_000):
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            return f.read(limit)
    except OSError:
        return ""


def read_json(path):
    try:
        d = json.loads(read_text(path, 20_000_000) or "{}")
        return d if isinstance(d, dict) else {}
    except ValueError:
        return {}


def frontmatter(text):
    """Split markdown into (metadata, body). Covers the YAML subset these files use."""
    m = re.match(r"---\s*\n(.*?)\n---\s*(?:\n|$)", text, re.S)
    if not m:
        return {}, text
    meta, key, block = {}, None, None
    for line in m.group(1).split("\n"):
        kv = re.match(r"([A-Za-z_][\w-]*):\s*(.*)$", line)
        if kv:
            key, val = kv.group(1), kv.group(2).strip()
            block = val[0] if val[:1] in (">", "|") and len(val) <= 2 else None
            meta[key] = "" if block or not val else _scalar(val)
        elif key and line.strip():
            item = re.match(r"\s*-\s+(.*)$", line)
            if item and not block:
                if not isinstance(meta[key], list):
                    meta[key] = []
                meta[key].append(_scalar(item.group(1)))
            elif isinstance(meta[key], str):
                meta[key] = (meta[key] + ("\n" if block == "|" else " ") + line.strip()).strip()
    return meta, text[m.end():]


class MetaCache:
    """What the headers of skills, commands and agents say, remembered between starts. Reading hundreds of small files
    takes seconds on a hard drive, so a file is only read again when its time or size has changed."""

    def __init__(self, path):
        self.path, self.changed, self.lock = Path(path), False, threading.Lock()
        d = read_json(self.path)
        self.items = d["items"] if d.get("format") == 1 and isinstance(d.get("items"), dict) else {}

    def get(self, file, keep, limit=400_000):
        """(metadata, body), where the body is shortened by keep()."""
        try:
            st = os.stat(file)
        except OSError:
            return {}, ""
        key, stamp = f"{keep.__name__}:{file}", [st.st_mtime_ns, st.st_size]
        hit = self.items.get(key)
        if not hit or hit[0] != stamp:
            meta, body = frontmatter(read_text(file, limit))
            hit = self.items[key] = [stamp, meta, keep(body)]
            self.changed = True
        return hit[1], hit[2]

    def save(self):
        with self.lock:
            if not self.changed:
                return
            self.changed = False
            if len(self.items) > 5000:  # left over from projects and plugins of long ago
                self.items = {}
                return
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.path.with_suffix(".tmp")
                tmp.write_text(json.dumps({"format": 1, "items": dict(self.items)}), "utf-8")
                os.replace(tmp, self.path)
            except OSError:
                pass  # only costs time at the next start


def no_body(body):
    return ""


def first_line(body):
    return body.strip().split("\n")[0][:1000]


def whole_body(body):
    return body


def _scalar(v):
    v = v.strip()
    if len(v) > 1 and v[0] == v[-1] and v[0] in "\"'":
        return v[1:-1]
    if v.startswith("[") and v.endswith("]"):
        return [_scalar(x) for x in v[1:-1].split(",") if x.strip()]
    return v


def as_list(v):
    if isinstance(v, list):
        return [str(x).strip() for x in v if str(x).strip()]
    # split on commas that are not inside Bash(...) style parentheses
    return [x.strip() for x in re.split(r",(?![^()]*\))", str(v or "")) if x.strip()]


def fingerprint(*parts):
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:16]


def expand(value, env):
    if isinstance(value, str):
        return re.sub(r"\$\{(\w+)(?::-([^}]*))?\}",
                      lambda m: env.get(m.group(1), m.group(2) if m.group(2) is not None else m.group(0)), value)
    if isinstance(value, list):
        return [expand(v, env) for v in value]
    if isinstance(value, dict):
        return {k: expand(v, env) for k, v in value.items()}
    return value


def find_bash():
    """Git Bash on Windows. System32 bash.exe is WSL, so it is skipped."""
    if os.name != "nt":
        return shutil.which("bash") or shutil.which("sh")
    git = shutil.which("git")
    roots = [Path(git).resolve().parents[1], Path(git).resolve().parents[2]] if git else []
    roots += [Path(os.environ.get(v, "C:/none")) / "Git" for v in ("ProgramFiles", "ProgramFiles(x86)")]
    for r in roots:
        for sub in ("bin/bash.exe", "usr/bin/bash.exe"):
            if (r / sub).exists():
                return str(r / sub)
    return None


class Extensions:
    def __init__(self, cwd, config, home=None, cache=None):
        self.cwd = Path(cwd)
        self.home = Path(home or Path.home())
        self.cache = cache or MetaCache(self.home / ".hearth" / "cache.json")
        self.config = config  # Hearth's own settings (a dict-like object)
        self.reload()

    # -- loading ---------------------------------------------------------
    def reload(self):
        c, p = self.home / ".claude", self.cwd / ".claude"
        self.user_settings = read_json(c / "settings.json")
        self.project_settings = [read_json(p / "settings.json"), read_json(p / "settings.local.json")]
        self.skills, self.commands, self.agents = {}, {}, {}
        self.hook_groups, self.mcp, self.plugins = [], [], []
        at_home = self.cwd.resolve() == self.home.resolve()
        self._scan(c, "", "user")
        if not at_home:
            self._scan(p, "", "project")
        self._load_plugins()
        self._add_hooks("user", self.user_settings.get("hooks"), {})
        if not at_home:
            for s in self.project_settings:
                self._add_hooks("project", s.get("hooks"), {})
        cj = read_json(self.home / ".claude.json")
        self._add_mcp("user", cj.get("mcpServers"), {})
        for key, proj in (cj.get("projects") or {}).items():
            if isinstance(proj, dict) and os.path.normcase(os.path.normpath(key)) == os.path.normcase(str(self.cwd)):
                self._add_mcp("project", proj.get("mcpServers"), {})
        self._add_mcp("hearth", read_json(self.home / ".hearth" / "mcp.json").get("mcpServers"), {})
        self._add_mcp("project", read_json(self.cwd / ".mcp.json").get("mcpServers"), {})
        self.rules = [{"name": f.stem, "text": read_text(f, 20_000), "path": str(f)}
                      for f in sorted((self.home / ".hearth" / "rules").glob("*.md"))]
        self.cache.save()

    def _scan(self, root, prefix, source, skills=("skills",), commands=("commands",), agents=("agents",)):
        for d in skills:
            base = root / d
            found = [base / "SKILL.md"] if (base / "SKILL.md").exists() else sorted(base.glob("*/SKILL.md"))
            for f in found:
                meta, _ = self.cache.get(f, no_body, 12_000)
                name = prefix + str(meta.get("name") or f.parent.name)
                self.skills[name] = {"name": name, "desc": _flat(meta.get("description")), "path": str(f),
                                     "source": source, "auto": _flat(meta.get("disable-model-invocation")) != "true"}
        for d in commands:
            base = root / d
            for f in [base] if base.suffix == ".md" and base.is_file() else sorted(base.glob("**/*.md")):
                meta, body = self.cache.get(f, first_line, 12_000)
                name = prefix + f.stem
                self.commands[name] = {"name": name, "path": str(f), "source": source,
                                       "desc": _flat(meta.get("description")) or _flat(body.strip().split("\n")[0]),
                                       "hint": _flat(meta.get("argument-hint"))}
        for d in agents:
            base = root / d
            for f in [base] if base.suffix == ".md" and base.is_file() else sorted(base.glob("*.md")):
                meta, body = self.cache.get(f, whole_body)
                if not meta.get("description"):
                    continue
                name = prefix + str(meta.get("name") or f.stem)
                self.agents[name] = {"name": name, "desc": _flat(meta["description"]), "source": source,
                                     "path": str(f), "tools": as_list(meta.get("tools")), "prompt": body.strip()}

    def _load_plugins(self):
        enabled = dict(self.user_settings.get("enabledPlugins") or {})
        for s in self.project_settings:
            # a project may switch an installed plugin off, but not on
            enabled.update({k: False for k, v in (s.get("enabledPlugins") or {}).items() if v is False})
        off_here = set(self.config.get("plugins_off") or [])
        installed = read_json(self.home / ".claude" / "plugins" / "installed_plugins.json").get("plugins") or {}
        for key, entries in installed.items():
            entries = entries if isinstance(entries, list) else [entries]
            entry = next((e for e in entries if isinstance(e, dict) and e.get("installPath")), None)
            if not entry:
                continue
            root = Path(entry["installPath"])
            name = key.split("@")[0]
            on = bool(enabled.get(key)) and key not in off_here and root.exists()
            before = len(self.skills), len(self.commands), len(self.agents)
            if on:
                man = read_json(root / ".claude-plugin" / "plugin.json")
                env = {**os.environ, "CLAUDE_PLUGIN_ROOT": root.as_posix()}

                def paths(k):
                    v = man.get(k)
                    extra = [x for x in (v if isinstance(v, list) else [v]) if isinstance(x, str)]
                    inside = [x for x in extra if _inside(root / x, root)]
                    return tuple(dict.fromkeys([k] + [os.path.normpath(x) for x in inside]))

                self._scan(root, name + ":", "plugin " + name, paths("skills"), paths("commands"), paths("agents"))
                hooks = man.get("hooks")
                if isinstance(hooks, str) and _inside(root / hooks, root):
                    hooks = read_json(root / hooks).get("hooks")
                self._add_hooks("plugin " + name, hooks if isinstance(hooks, dict) else
                                read_json(root / "hooks" / "hooks.json").get("hooks"), env, root)
                servers = read_json(root / ".mcp.json")
                servers = servers.get("mcpServers", servers)
                if isinstance(man.get("mcpServers"), dict):
                    servers = {**servers, **man["mcpServers"]}
                self._add_mcp("plugin " + name, servers, env)
            self.plugins.append({"key": key, "name": name, "version": entry.get("version", ""), "on": on,
                                 "claude_enabled": bool(enabled.get(key)),
                                 "skills": len(self.skills) - before[0], "commands": len(self.commands) - before[1],
                                 "agents": len(self.agents) - before[2]})

    def _add_hooks(self, source, hooks, env, root=None):
        if not isinstance(hooks, dict):
            return
        items = []
        for event, groups in hooks.items():
            if event not in HOOK_EVENTS or not isinstance(groups, list):
                continue
            for g in groups:
                for h in (g.get("hooks") or []) if isinstance(g, dict) else []:
                    if h.get("type", "command") == "command" and h.get("command"):
                        items.append({"event": event, "matcher": g.get("matcher") or "", "command": h["command"],
                                      "timeout": h.get("timeout") or 60, "async": bool(h.get("async"))})
        if items:
            key = "hooks:" + fingerprint(source, str(self.cwd) if source == "project" else "", items)
            self.hook_groups.append({"key": key, "source": source, "items": items, "root": str(root or ""),
                                     "on": key in (self.config.get("trusted") or [])})

    def _add_mcp(self, source, servers, env):
        for name, spec in (servers or {}).items():
            if not isinstance(spec, dict) or not (spec.get("command") or spec.get("url")):
                continue
            key = "mcp:" + fingerprint(source, name, spec, str(self.cwd) if source == "project" else "")
            safe = re.sub(r"[^A-Za-z0-9_-]", "_", name)
            self.mcp.append({"key": key, "name": safe, "source": source, "spec": expand(spec, env or dict(os.environ)),
                             "what": spec.get("url") or " ".join([str(spec.get("command")), *map(str, spec.get("args") or [])]),
                             "on": key in (self.config.get("trusted") or [])})

    # -- instructions ----------------------------------------------------
    def memory_files(self):
        """CLAUDE.md files, broadest first, with @imports resolved."""
        out, seen = [], set()
        dirs = [self.cwd, *self.cwd.parents]
        if self.home in dirs:
            dirs = dirs[:dirs.index(self.home)]
        candidates = [self.home / ".claude" / "CLAUDE.md"]
        for d in reversed(dirs):
            candidates += [d / "CLAUDE.md", d / ".claude" / "CLAUDE.md", d / "CLAUDE.local.md"]
        for f in candidates:
            self._import(f, out, seen, 0)
        return out

    def _import(self, f, out, seen, depth):
        key = os.path.normcase(str(f))
        if key in seen or depth > 3 or not f.is_file():
            return
        seen.add(key)
        text = read_text(f, 100_000)
        out.append({"path": str(f), "text": text})
        for m in re.finditer(r"(?:^|\s)@((?:~/|\.{0,2}/)?[\w./-]+\.md)\b", text):
            target = self.home / m.group(1)[2:] if m.group(1).startswith("~/") else f.parent / m.group(1)
            if _inside(target, self.cwd) or _inside(target, self.home / ".claude"):
                self._import(target.resolve(), out, seen, depth + 1)

    def permission_rules(self):
        """A project's own files may tighten permissions but never loosen them."""
        user = self.user_settings.get("permissions") or {}
        rules = {k: list(user.get(k) or []) for k in ("allow", "ask", "deny")}
        for s in self.project_settings:
            p = s.get("permissions") or {}
            rules["ask"] += p.get("ask") or []
            rules["deny"] += p.get("deny") or []
        rules["allow"] += self.config.get("allow") or []
        return rules

    def ruleset_for(self, params_b):
        return "standard" if params_b is None else "small" if params_b <= 9 else "standard" if params_b <= 40 else "large"

    def body(self, item, args=""):
        """The text of a skill or command, with arguments filled in."""
        path = Path(item["path"])
        _, text = frontmatter(read_text(path))
        words = args.split()
        used = "$ARGUMENTS" in text or re.search(r"\$\d", text)
        text = text.replace("$ARGUMENTS", args)
        text = re.sub(r"\$(\d)", lambda m: words[int(m.group(1)) - 1] if 0 < int(m.group(1)) <= len(words) else "", text) \
            if used and re.search(r"\$\d", text) else text
        if item["source"].startswith("plugin "):
            root = next((p for p in path.parents if (p / ".claude-plugin").exists()), path.parent)
            text = text.replace("${CLAUDE_PLUGIN_ROOT}", root.as_posix())
        if args and not used:
            text += f"\n\nArguments: {args}"
        if path.name == "SKILL.md":
            text = f"Skill folder: {path.parent.as_posix()}\n\n{text}"
        return text.strip()

    def search(self, table, query, n=8):
        words = [w for w in re.split(r"\W+", query.lower()) if len(w) > 2]

        def score(item):
            name, desc = item["name"].lower(), item["desc"].lower()
            return sum(3 * (w in name) + (w in desc) for w in words)

        ranked = sorted(((score(i), i) for i in table.values()), key=lambda t: -t[0])
        return [i for s, i in ranked[:n] if s > 0]

    # -- hooks -----------------------------------------------------------
    def run_hooks(self, event, payload, target=""):
        """Run trusted hooks. Returns {"block": reason|None, "context": [..], "decision": .., "input": ..}."""
        res = {"block": None, "context": [], "decision": None, "input": None}
        for g in self.hook_groups:
            if not g["on"]:
                continue
            for h in g["items"]:
                if h["event"] != event or not _matches(h["matcher"], target):
                    continue
                self._run_one(g, h, {**payload, "hook_event_name": event}, res)
                if res["block"]:
                    return res
        return res

    def _run_one(self, group, hook, payload, res):
        env = {**os.environ, "CLAUDE_PROJECT_DIR": self.cwd.as_posix()}
        command = hook["command"]
        if group["root"]:
            env["CLAUDE_PLUGIN_ROOT"] = Path(group["root"]).as_posix()
        bash = find_bash()
        argv = [bash, "-c", command] if bash else command
        p = track(subprocess.Popen(argv, shell=not bash, cwd=self.cwd, env=env, stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NO_WINDOW))
        data = json.dumps(payload).encode()
        if hook["async"]:
            import threading
            threading.Thread(target=lambda: _finish(p, data, hook["timeout"]), daemon=True).start()
            return
        out, err, code = _finish(p, data, hook["timeout"])
        if code == 2:
            res["block"] = err.strip() or "Blocked by a hook."
            return
        if code != 0 or not out.strip():
            return
        try:
            d = json.loads(out)
        except ValueError:
            if payload["hook_event_name"] in ("UserPromptSubmit", "SessionStart"):
                res["context"].append(out.strip()[:8000])
            return
        if not isinstance(d, dict):
            return
        spec = d.get("hookSpecificOutput") or {}
        if spec.get("additionalContext"):
            res["context"].append(str(spec["additionalContext"])[:8000])
        if spec.get("updatedInput"):
            res["input"] = spec["updatedInput"]
        res["decision"] = spec.get("permissionDecision") or res["decision"]
        if d.get("decision") == "block" or res["decision"] == "deny" or d.get("continue") is False:
            res["block"] = str(spec.get("permissionDecisionReason") or d.get("reason") or d.get("stopReason")
                               or "Blocked by a hook.")


def _finish(p, data, timeout):
    try:
        out, err = p.communicate(data, timeout=timeout)
        return out.decode("utf-8", "replace"), err.decode("utf-8", "replace"), p.returncode
    except subprocess.TimeoutExpired:
        kill_tree(p)
        return "", "The hook timed out.", 1


_JOBS = {}  # pid -> Windows job handle


def track(p):
    """Put a new process in a job, so that everything it starts can be ended with it, and ends when Hearth does.
    Following parent ids is not enough: Git Bash detaches its children from the process tree."""
    if os.name != "nt":
        return p
    import ctypes
    from ctypes import wintypes as w
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype = w.HANDLE
    k.CreateJobObjectW.argtypes = [w.LPVOID, w.LPCWSTR]
    k.SetInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD]
    k.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
    job = k.CreateJobObjectW(None, None)
    info = (ctypes.c_byte * 144)()  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION on 64-bit Windows
    ctypes.c_uint32.from_buffer(info, 16).value = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    k.SetInformationJobObject(job, 9, info, 144)
    if job and k.AssignProcessToJobObject(job, w.HANDLE(int(p._handle))):
        _JOBS[p.pid] = job
    return p


def kill_tree(p):
    """End a process Hearth started, together with its children."""
    job = _JOBS.pop(p.pid, None)
    if job:
        import ctypes
        from ctypes import wintypes as w
        k = ctypes.WinDLL("kernel32")
        k.TerminateJobObject.argtypes = [w.HANDLE, w.UINT]
        k.CloseHandle.argtypes = [w.HANDLE]
        k.QueryInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD, w.LPVOID]
        k.TerminateJobObject(job, 1)
        info = (ctypes.c_byte * 48)()  # JOBOBJECT_BASIC_ACCOUNTING_INFORMATION
        for _ in range(200):  # ending takes a moment, and until then the folder is still in use
            if not k.QueryInformationJobObject(job, 1, info, 48, None) or not ctypes.c_uint32.from_buffer(info, 40).value:
                break
            time.sleep(0.01)
        k.CloseHandle(job)
    if p.poll() is None:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True, creationflags=NO_WINDOW)
        else:
            p.kill()


def _matches(pattern, target):
    if pattern in ("", "*"):
        return True
    try:
        return re.fullmatch(pattern, target) is not None or (pattern[0] == "^" and re.match(pattern, target) is not None)
    except re.error:
        return pattern == target


def _inside(path, root):
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except (ValueError, OSError):
        return False


def _flat(v):
    if isinstance(v, list):
        v = ", ".join(map(str, v))
    return " ".join(str(v or "").split())
