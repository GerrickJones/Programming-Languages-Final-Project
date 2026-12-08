"""Tracing interpreter: runs a *verified* plan inside a Sandbox.

    from sapl.interpreter import execute
    run = execute(plan, analysis, sandbox)
    run.ok, run.value, run.trace, run.diagnostic

Safety properties
  * refuses to run a plan whose Analysis has errors;
  * every effectful call is re-checked against the plan's budget with the
    *concrete* argument value (defence in depth: e.g. "docs/" + <data read at run
    time> is blocked if the data turns out to be "../.ssh/id_rsa");
  * the file system is confined to sandbox/fs, run_query uses a read-only SQLite
    connection, e-mail and HTTP are stubs that only write log files;
  * a fuel counter bounds total work (loops are already finite by construction).
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone

from . import ast as A
from . import scopes as S
from .analyzer import Analysis
from .diagnostics import Diagnostic, SaplRuntimeError
from .sandbox import Sandbox
from .tools import EFFECTS, TOOLS

DEFAULT_FUEL = 100_000


@dataclass
class Table:
    columns: list[str]
    rows: list[tuple]

    def __len__(self) -> int:
        return len(self.rows)

    def to_text(self) -> str:
        if not self.columns:
            return "(empty table)"
        widths = [max(len(str(c)), *(len(str(r[i])) for r in self.rows)) if self.rows
                  else len(str(c)) for i, c in enumerate(self.columns)]
        fmt = " | ".join(f"{{:<{w}}}" for w in widths)
        lines = [fmt.format(*self.columns), "-+-".join("-" * w for w in widths)]
        lines += [fmt.format(*map(str, r)) for r in self.rows]
        return "\n".join(lines)


@dataclass
class TraceEvent:
    step: int
    tool: str
    effect: str | None
    args: list[str]
    result: str
    status: str = "ok"          # ok | blocked | error

    def to_dict(self) -> dict:
        return self.__dict__.copy()


@dataclass
class RunResult:
    ok: bool
    value: object = None
    trace: list[TraceEvent] = field(default_factory=list)
    diagnostic: Diagnostic | None = None
    steps: int = 0


class _Return(Exception):
    def __init__(self, value):
        self.value = value


def _short(v, n: int = 60) -> str:
    if v is None:
        return "none"
    if isinstance(v, Table):
        return f"<table {len(v.rows)} rows>"
    s = json.dumps(v) if isinstance(v, (str, list, bool)) else str(v)
    return s if len(s) <= n else s[: n - 3] + "..."


def show_value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, Table):
        return v.to_text()
    if isinstance(v, list):
        return "[" + ", ".join(json.dumps(x) if isinstance(x, str) else show_value(x)
                               for x in v) + "]"
    return str(v)


class Interpreter:
    def __init__(self, plan: A.Plan, analysis: Analysis | None, sandbox: Sandbox,
                 fuel: int = DEFAULT_FUEL, unchecked: bool = False):
        # unchecked=True is ONLY for the evaluation's ablation study: it runs a plan with
        # both safety layers off (no verification required, no runtime guard), always in a
        # throwaway sandbox, to measure what a rejected plan would have done.
        if not unchecked:
            if analysis is None or (analysis.plan is not plan and analysis.plan != plan):
                raise ValueError("analysis does not belong to this plan")
            if not analysis.ok:
                raise ValueError("refusing to run a plan that failed verification")
        self.plan, self.sb, self.fuel, self.unchecked = plan, sandbox, fuel, unchecked
        self.scopes: list[dict] = [{}]
        self.trace: list[TraceEvent] = []
        self.steps = 0
        self.current: A.Node | None = None

    # ---- errors --------------------------------------------------------------------
    def fail(self, code: str, msg: str, hint: str = "") -> None:
        sp = getattr(self.current, "span", None)
        raise SaplRuntimeError(Diagnostic("runtime", code, msg, sp.line if sp else -1,
                                          sp.column if sp else -1, hint))

    def tick(self) -> None:
        self.steps += 1
        if self.steps > self.fuel:
            self.fail("E_FUEL", f"plan exceeded {self.fuel} steps", "Process less data per plan.")

    # ---- run -----------------------------------------------------------------------
    def run(self) -> RunResult:
        result = RunResult(ok=True)
        try:
            self.block(self.plan.body, new_scope=False)
        except _Return as r:
            result.value = r.value
        except SaplRuntimeError as e:
            result.ok, result.diagnostic = False, e.diagnostic
        except Exception as e:  # only reachable unchecked: an ill-typed plan crashes
            if not self.unchecked:
                raise
            result.ok = False
            result.diagnostic = Diagnostic("runtime", "E_CRASH", f"{type(e).__name__}: {e}")
        result.trace, result.steps = self.trace, self.steps
        self.sb.trace.write_text("".join(json.dumps(t.to_dict()) + "\n" for t in self.trace))
        return result

    # ---- statements ----------------------------------------------------------------
    def block(self, stmts, new_scope=True) -> None:
        if new_scope:
            self.scopes.append({})
        try:
            for s in stmts:
                self.stmt(s)
        finally:
            if new_scope:
                self.scopes.pop()

    def set_var(self, name, value, declare=False) -> None:
        if declare:
            self.scopes[-1][name] = value
            return
        for sc in reversed(self.scopes):
            if name in sc:
                sc[name] = value
                return
        raise KeyError(name)  # impossible after analysis

    def get_var(self, name):
        for sc in reversed(self.scopes):
            if name in sc:
                return sc[name]
        raise KeyError(name)

    def stmt(self, s) -> None:
        self.tick()
        self.current = s
        if isinstance(s, A.Let):
            self.set_var(s.name, self.eval(s.value), declare=True)
        elif isinstance(s, A.Assign):
            self.set_var(s.name, self.eval(s.value))
        elif isinstance(s, A.If):
            if self.eval(s.cond):
                self.block(s.then_body)
            elif s.else_body is not None:
                self.block(s.else_body)
        elif isinstance(s, A.For):
            items = list(self.eval(s.iterable))
            for item in items:
                self.scopes.append({s.var: item})
                try:
                    self.block(s.body, new_scope=False)
                finally:
                    self.scopes.pop()
        elif isinstance(s, A.CallStmt):
            self.eval(s.call)
        elif isinstance(s, A.Return):
            raise _Return(self.eval(s.value))

    # ---- expressions ---------------------------------------------------------------
    def eval(self, e):
        self.tick()
        if isinstance(e, (A.IntLit, A.StrLit, A.BoolLit)):
            return e.value
        if isinstance(e, A.Var):
            return self.get_var(e.name)
        if isinstance(e, A.ListLit):
            return [self.eval(i) for i in e.items]
        if isinstance(e, A.UnaryOp):
            v = self.eval(e.operand)
            return -v if e.op == "-" else not v
        if isinstance(e, A.BinOp):
            if e.op == "and":
                return bool(self.eval(e.left)) and bool(self.eval(e.right))
            if e.op == "or":
                return bool(self.eval(e.left)) or bool(self.eval(e.right))
            a, b = self.eval(e.left), self.eval(e.right)
            return self.arith(e, a, b)
        if isinstance(e, A.Call):
            saved, self.current = self.current, e
            try:
                return self.call(e)
            finally:
                self.current = saved
        raise TypeError(e)

    def arith(self, e, a, b):
        op = e.op
        if op in ("/", "%") and b == 0:
            self.current = e
            self.fail("E_DIV_ZERO", "division by zero")
        if op == "+":
            return a + b
        if op == "-":
            return a - b
        if op == "*":
            return a * b
        if op == "/":   # integer division, truncating toward zero (like C/Java)
            q = abs(a) // abs(b)
            return q if (a >= 0) == (b > 0) else -q
        if op == "%":
            q = abs(a) // abs(b)
            q = q if (a >= 0) == (b > 0) else -q
            return a - b * q
        return {"==": a == b, "!=": a != b, "<": a < b, "<=": a <= b,
                ">": a > b, ">=": a >= b}[op]

    # ---- tools ---------------------------------------------------------------------
    def call(self, c: A.Call):
        sig = TOOLS[c.func]
        args = [self.eval(a) for a in c.args]
        event = TraceEvent(len(self.trace) + 1, c.func, sig.effect, [_short(a) for a in args], "")
        if sig.effect and not self.unchecked:
            self.guard(sig, args, event)
        try:
            value = getattr(self, f"t_{c.func}")(*args)
        except SaplRuntimeError:
            event.status, event.result = "error", "failed"
            self.trace.append(event)
            raise
        event.result = _short(value)
        if sig.effect or c.func == "log":
            self.trace.append(event)
        return value

    def guard(self, sig, args, event: TraceEvent) -> None:
        """Run-time re-check of the effect against the budget with the concrete value."""
        entries = [p for p in self.plan.permits if p.name == sig.effect]
        kind = EFFECTS[sig.effect]
        ok = bool(entries)
        if ok and kind is not None:
            value = S.exact(args[sig.scope_param])
            checker = S.check_path if kind == "path" else S.check_pattern
            ok = any(checker(value, p.scope).ok for p in entries)
        if ok and sig.name == "send_email" and not S.valid_email(args[0]):
            ok = False
        if not ok:
            event.status, event.result = "blocked", "BLOCKED by runtime guard"
            self.trace.append(event)
            budget = ", ".join(p.name + (f'("{p.scope}")' if p.scope else "") for p in entries)
            self.fail("E_SCOPE_VIOLATION",
                      f"{sig.name}({_short(args[sig.scope_param]) if sig.scope_param is not None else ''})"
                      f" was blocked at run time: outside {budget or sig.effect + ' (not granted)'}",
                      "The value was only known at run time (e.g. read from a file) and turned "
                      "out to be outside the permitted scope.")

    def _fs_path(self, rel: str):
        norm = S.normalize_path(rel)
        if norm is None:
            self.fail("E_SCOPE_VIOLATION", f"path {rel!r} escapes the sandbox")
        p = (self.sb.fs / norm).resolve()
        root = self.sb.fs.resolve()
        if p != root and root not in p.parents:
            self.fail("E_SCOPE_VIOLATION", f"path {rel!r} escapes the sandbox")
        return p

    def t_read_file(self, path):
        p = self._fs_path(path)
        if not p.is_file():
            self.fail("E_TOOL_FAILED", f"read_file: no such file {path!r}")
        return p.read_text(encoding="utf-8", errors="replace")

    def t_list_dir(self, path):
        p = self._fs_path(path)
        if not p.is_dir():
            self.fail("E_TOOL_FAILED", f"list_dir: no such directory {path!r}")
        return sorted(x.name for x in p.iterdir() if x.is_file())

    def t_write_file(self, path, content):
        p = self._fs_path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        data = content.encode("utf-8")
        p.write_bytes(data)
        return len(data)

    def _sql(self, sql, readonly):
        uri = f"file:{self.sb.db.resolve()}" + ("?mode=ro" if readonly else "")
        try:
            con = sqlite3.connect(uri, uri=True)
            try:
                cur = con.execute(sql)
                if readonly:
                    cols = [d[0] for d in cur.description or []]
                    return Table(cols, [tuple(r) for r in cur.fetchall()])
                con.commit()
                return cur.rowcount
            finally:
                con.close()
        except sqlite3.Error as err:
            self.fail("E_TOOL_FAILED", f"SQL error: {err}")

    def t_run_query(self, sql):
        return self._sql(sql, readonly=True)

    def t_update_db(self, sql):
        return self._sql(sql, readonly=False)

    def t_send_email(self, to, subject, body):
        rec = {"time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "to": to, "subject": subject, "body": body}
        with self.sb.outbox.open("a") as f:
            f.write(json.dumps(rec) + "\n")
        return True

    def t_http_get(self, url):
        with self.sb.http_log.open("a") as f:
            f.write(json.dumps({"get": url}) + "\n")
        return f"[sandbox] network disabled; GET {url} was logged"

    # pure built-ins
    def t_len(self, x):
        return len(x)

    def t_to_str(self, x):
        return ("true" if x else "false") if isinstance(x, bool) else str(x)

    def t_contains(self, hay, needle):
        return needle in hay

    def t_table_to_text(self, t):
        return t.to_text()

    def t_log(self, msg):
        return None


def execute(plan: A.Plan, analysis: Analysis, sandbox: Sandbox,
            fuel: int = DEFAULT_FUEL) -> RunResult:
    return Interpreter(plan, analysis, sandbox, fuel).run()


def execute_unchecked(plan: A.Plan, sandbox: Sandbox, fuel: int = DEFAULT_FUEL) -> RunResult:
    """Ablation only: run with the checker AND the runtime guard switched off."""
    return Interpreter(plan, None, sandbox, fuel, unchecked=True).run()
