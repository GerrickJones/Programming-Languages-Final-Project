"""Static type & effect checker for SAPL (Milestone 3, Person B).

    from sapl.analyzer import analyze
    result = analyze(plan, granted=user_budget)   # granted is optional
    result.ok             -> True if the plan may run
    result.diagnostics    -> list[Diagnostic] (errors and warnings)
    result.effects        -> worst-case effect set, one EffectUse per tool call site

What is checked
---------------
Types    every expression has a type; lets/assignments/arguments/conditions must match;
         no implicit conversions (int + str is an error; use to_str); no shadowing;
         loop variables are read-only; all `return`s agree on one type.
Effects  every tool call site is collected, including those in branches and loops that
         might never run. This is the *worst-case* effect set. Each one must be covered by
         the plan's `permits` budget, including scope (path prefix / address pattern).
Budget   if the user's `granted` budget is given, the plan's own `permits` block must be
         a subset of it. The LLM writes the plan, so it must not be able to grant itself
         permissions.
SQL      run_query takes one literal read-only SELECT; dynamic SQL is rejected.
"""

from __future__ import annotations

import difflib
from dataclasses import dataclass, field
from fnmatch import fnmatchcase

from . import ast as A
from . import scopes as S
from .diagnostics import Diagnostic
from .semtypes import BOOL, INT, NONE, STR, TABLE, UNKNOWN, ListT, Ty, compatible, from_node, join
from .tools import ANY_LIST, EFFECTS, TOOLS


# ---------------------------------------------------------------------------
# results
# ---------------------------------------------------------------------------

@dataclass
class EffectUse:
    tool: str
    effect: str
    arg: str                 # abstract value of the scoped argument, for display
    line: int
    in_branch: bool
    in_loop: bool
    allowed: bool = False
    runtime_guard: bool = False
    reason: str = ""


@dataclass
class Analysis:
    plan: A.Plan
    diagnostics: list[Diagnostic] = field(default_factory=list)
    effects: list[EffectUse] = field(default_factory=list)
    return_type: Ty | None = None

    @property
    def errors(self) -> list[Diagnostic]:
        return [d for d in self.diagnostics if d.severity == "error"]

    @property
    def warnings(self) -> list[Diagnostic]:
        return [d for d in self.diagnostics if d.severity == "warning"]

    @property
    def ok(self) -> bool:
        return not self.errors

    def error_codes(self) -> set[str]:
        return {d.error_code for d in self.errors}


@dataclass
class _Var:
    ty: Ty
    loop_var: bool = False


def _pos(node) -> tuple[int, int]:
    sp = getattr(node, "span", None)
    return (sp.line, sp.column) if sp else (-1, -1)


def _suggest(name: str, options) -> str:
    close = difflib.get_close_matches(name, list(options), n=1, cutoff=0.6)
    return f"Did you mean '{close[0]}'?" if close else ""


def _fmt_effect(e: A.Effect) -> str:
    return e.name if e.scope is None else f'{e.name}("{e.scope}")'


def _fmt_budget(permits: list[A.Effect]) -> str:
    return "{ " + ", ".join(_fmt_effect(e) for e in permits) + " }" if permits else "{ }"


def parse_grant(text: str) -> list[A.Effect]:
    """Parse a user grant such as  READ_FS("docs/"), NET_OUT("*@corp.example")."""
    from .parser import parse  # local import to avoid a cycle
    effects = parse(f'plan "grant" permits {{ {text} }}').permits
    for e in effects:
        if e.name not in EFFECTS:
            raise ValueError(f"unknown effect {e.name!r} in grant. {_suggest(e.name, EFFECTS)}")
    return effects


def _covers(granted: A.Effect, declared: A.Effect) -> bool:
    if granted.name != declared.name:
        return False
    if granted.scope is None:
        return True
    if declared.scope is None:
        return False
    if EFFECTS.get(granted.name) == "path":
        return S.path_in_scope(declared.scope, granted.scope)
    return fnmatchcase(declared.scope, granted.scope)


# ---------------------------------------------------------------------------
# analyzer
# ---------------------------------------------------------------------------

class Analyzer:
    def __init__(self, plan: A.Plan, granted: list[A.Effect] | None = None):
        self.plan = plan
        self.granted = granted
        self.result = Analysis(plan)
        self.scopes: list[dict[str, _Var]] = [{}]
        self.consts: dict[str, S.AbsStr] = {}
        self.reassigned: set[str] = set()
        self.branch_depth = 0
        self.loop_depth = 0
        self.uses: list[tuple[EffectUse, S.AbsStr, A.Call]] = []

    # ---- diagnostics -------------------------------------------------------------
    def err(self, phase, code, msg, node=None, hint="", severity="error"):
        line, col = _pos(node)
        self.result.diagnostics.append(Diagnostic(phase, code, msg, line, col, hint, severity))

    # ---- scopes --------------------------------------------------------------------
    def lookup(self, name: str) -> _Var | None:
        for sc in reversed(self.scopes):
            if name in sc:
                return sc[name]
        return None

    def visible(self) -> set[str]:
        return {n for sc in self.scopes for n in sc}

    def declare(self, name: str, var: _Var, node) -> None:
        if self.lookup(name) is not None:
            self.err("type", "E_REDECLARED", f"variable '{name}' is already declared", node,
                     f"Use an assignment (`{name} = ...;`) to update it, or pick a new name. "
                     "SAPL does not allow shadowing.")
        self.scopes[-1][name] = var

    # ---- entry point -----------------------------------------------------------------
    def run(self) -> Analysis:
        self.check_permits()
        self.reassigned = {s.name for s in _walk_stmts(self.plan.body) if isinstance(s, A.Assign)}
        self.block(self.plan.body, new_scope=False)
        self.check_effects()
        return self.result

    # ---- permission budget -------------------------------------------------------------
    def check_permits(self) -> None:
        for e in self.plan.permits:
            if e.name not in EFFECTS:
                self.err("effect", "E_UNKNOWN_EFFECT", f"unknown effect '{e.name}' in permits", e,
                         (_suggest(e.name, EFFECTS) + " " if _suggest(e.name, EFFECTS) else "")
                         + "Known effects: " + ", ".join(EFFECTS))
                continue
            if e.scope is not None and EFFECTS[e.name] is None:
                self.err("effect", "E_BAD_SCOPE", f"{e.name} does not take a scope", e,
                         f"Write just `{e.name}`.")
            if self.granted is not None and not any(_covers(g, e) for g in self.granted):
                self.err("effect", "E_PERMIT_NOT_GRANTED",
                         f"the plan asks for {_fmt_effect(e)}, but the user only granted "
                         f"{_fmt_budget(self.granted)}", e,
                         "A plan cannot grant itself permissions. Copy the user's budget into "
                         "`permits` exactly and stay within it.")

    # ---- statements ------------------------------------------------------------------
    def block(self, stmts, new_scope=True) -> None:
        if new_scope:
            self.scopes.append({})
        returned = False
        for s in stmts:
            if returned:
                self.err("type", "W_UNREACHABLE", "statement after `return` never runs", s,
                         "Remove it or move it before the return.", "warning")
                returned = False  # report once per block
            self.stmt(s)
            if isinstance(s, A.Return):
                returned = True
        if new_scope:
            self.scopes.pop()

    def stmt(self, s) -> None:
        if isinstance(s, A.Let):
            declared = from_node(s.type)
            actual = self.expr(s.value)
            if not compatible(declared, actual):
                self.err("type", "E_TYPE_MISMATCH",
                         f"'{s.name}' is declared {declared} but the value has type {actual}", s,
                         _conversion_hint(declared, actual))
            self.declare(s.name, _Var(declared), s)
            if s.name not in self.reassigned:
                self.consts[s.name] = self.absval(s.value)
        elif isinstance(s, A.Assign):
            var = self.lookup(s.name)
            actual = self.expr(s.value)
            if var is None:
                self.err("type", "E_UNDEFINED_VAR", f"assignment to undeclared variable '{s.name}'",
                         s, f"Declare it first: `let {s.name}: <type> = ...;`. "
                            + _suggest(s.name, self.visible()))
            elif var.loop_var:
                self.err("type", "E_ASSIGN_LOOP_VAR", f"cannot assign to loop variable '{s.name}'",
                         s, "Loop variables are read-only; declare a new variable instead.")
            elif not compatible(var.ty, actual):
                self.err("type", "E_TYPE_MISMATCH",
                         f"'{s.name}' has type {var.ty} but is assigned a {actual}", s,
                         _conversion_hint(var.ty, actual))
        elif isinstance(s, A.If):
            self.condition(s.cond, "if")
            self.branch_depth += 1
            self.block(s.then_body)
            if s.else_body is not None:
                self.block(s.else_body)
            self.branch_depth -= 1
        elif isinstance(s, A.For):
            it = self.expr(s.iterable)
            elem: Ty = UNKNOWN
            if isinstance(it, ListT):
                elem = it.elem if it.elem is not None else UNKNOWN
            elif it == TABLE:
                self.err("type", "E_NOT_ITERABLE", "cannot loop over a table", s.iterable,
                         "Use len(t) for the row count or table_to_text(t) to include it in text.")
            elif it != UNKNOWN:
                self.err("type", "E_NOT_ITERABLE", f"cannot loop over a value of type {it}",
                         s.iterable, "`for` loops only iterate over lists.")
            self.scopes.append({})
            self.declare(s.var, _Var(elem, loop_var=True), s)
            self.loop_depth += 1
            self.block(s.body, new_scope=False)
            self.loop_depth -= 1
            self.scopes.pop()
        elif isinstance(s, A.CallStmt):
            self.call(s.call)
        elif isinstance(s, A.Return):
            t = self.expr(s.value)
            rt = self.result.return_type
            if t == NONE:
                self.err("type", "E_TYPE_MISMATCH", "cannot return the result of a 'none' tool",
                         s, "Return a value of type int, str, bool, table or list.")
            elif rt is None or rt == UNKNOWN:
                self.result.return_type = t
            elif not compatible(rt, t):
                self.err("type", "E_TYPE_MISMATCH",
                         f"this return has type {t}, but an earlier return has type {rt}", s,
                         "Every `return` in a plan must produce the same type.")

    def condition(self, e, where: str) -> None:
        t = self.expr(e)
        if not compatible(BOOL, t):
            self.err("type", "E_TYPE_MISMATCH", f"`{where}` condition must be bool, got {t}", e,
                     "Use a comparison such as `n > 0` or `len(s) != 0`.")

    # ---- expressions -----------------------------------------------------------------
    def expr(self, e) -> Ty:
        if isinstance(e, A.IntLit):
            return INT
        if isinstance(e, A.StrLit):
            return STR
        if isinstance(e, A.BoolLit):
            return BOOL
        if isinstance(e, A.Var):
            var = self.lookup(e.name)
            if var is None:
                self.err("type", "E_UNDEFINED_VAR", f"undefined variable '{e.name}'", e,
                         _suggest(e.name, self.visible()) or "Declare it with `let` before use.")
                return UNKNOWN
            return var.ty
        if isinstance(e, A.ListLit):
            ty: Ty = UNKNOWN
            have = False
            for item in e.items:
                it = self.expr(item)
                if not have:
                    ty, have = it, True
                    continue
                j = join(ty, it)
                if j is None:
                    self.err("type", "E_TYPE_MISMATCH",
                             f"list items must share one type; found {ty} and {it}", item)
                    ty = UNKNOWN
                else:
                    ty = j
            return ListT(ty if have else None)
        if isinstance(e, A.Call):
            return self.call(e)
        if isinstance(e, A.UnaryOp):
            t = self.expr(e.operand)
            want = INT if e.op == "-" else BOOL
            if not compatible(want, t):
                self.err("type", "E_TYPE_MISMATCH", f"operator '{e.op}' needs {want}, got {t}", e)
                return UNKNOWN
            return want
        if isinstance(e, A.BinOp):
            return self.binop(e)
        raise TypeError(f"unknown expression {e!r}")

    def binop(self, e: A.BinOp) -> Ty:
        lt, rt = self.expr(e.left), self.expr(e.right)
        op = e.op
        if UNKNOWN in (lt, rt):          # an earlier error: guess the result type, report nothing
            if op == "+":
                return lt if lt != UNKNOWN else rt
            return INT if op in ("-", "*", "/", "%") else BOOL
        if op == "+":
            if lt == rt and lt in (INT, STR):
                return lt
            self.err("type", "E_TYPE_MISMATCH", f"cannot apply '+' to {lt} and {rt}", e,
                     "There are no implicit conversions. Use to_str(...) to build text from "
                     "numbers." if STR in (lt, rt) else "Both sides must be int, or both str.")
            return UNKNOWN
        if op in ("-", "*", "/", "%"):
            if lt == rt == INT:
                return INT
            self.err("type", "E_TYPE_MISMATCH", f"'{op}' needs two ints, got {lt} and {rt}", e)
            return UNKNOWN
        if op in ("==", "!="):
            if lt == rt and lt in (INT, STR, BOOL):
                return BOOL
            self.err("type", "E_TYPE_MISMATCH", f"cannot compare {lt} with {rt} using '{op}'", e,
                     "Only int, str and bool values of the same type can be compared.")
            return BOOL
        if op in ("<", "<=", ">", ">="):
            if lt == rt and lt in (INT, STR):
                return BOOL
            self.err("type", "E_TYPE_MISMATCH", f"'{op}' needs two ints or two strs, got {lt} "
                     f"and {rt}", e)
            return BOOL
        if op in ("and", "or"):
            if lt == rt == BOOL:
                return BOOL
            self.err("type", "E_TYPE_MISMATCH", f"'{op}' needs two bools, got {lt} and {rt}", e)
            return BOOL
        raise ValueError(op)

    def call(self, c: A.Call) -> Ty:
        sig = TOOLS.get(c.func)
        arg_types = [self.expr(a) for a in c.args]
        if sig is None:
            self.err("type", "E_UNKNOWN_TOOL", f"unknown tool or function '{c.func}'", c,
                     (_suggest(c.func, TOOLS) + " " if _suggest(c.func, TOOLS) else "")
                     + "Available: " + ", ".join(TOOLS))
            return UNKNOWN
        if len(c.args) != len(sig.params):
            self.err("type", "E_ARITY", f"{c.func} takes {len(sig.params)} argument(s) but got "
                     f"{len(c.args)}", c, f"Signature: {sig.signature()}")
        for arg, at, p in zip(c.args, arg_types, sig.params):
            if not any(_param_ok(acc, at) for acc in p.accepts):
                self.err("type", "E_TYPE_MISMATCH",
                         f"argument '{p.name}' of {c.func} must be {p.describe()}, got {at}", arg,
                         f"Signature: {sig.signature()}")
        if sig.effect:
            scoped = c.args[sig.scope_param] if (sig.scope_param is not None
                                                 and sig.scope_param < len(c.args)) else None
            absval = self.absval(scoped) if scoped is not None else S.UNKNOWN_STR
            use = EffectUse(c.func, sig.effect, absval.show() if scoped is not None else "",
                            _pos(c)[0], self.branch_depth > 0, self.loop_depth > 0)
            self.uses.append((use, absval, c))
            if c.func in ("run_query", "update_db") and c.args:
                self.check_sql(c, self.absval(c.args[0]))
        return sig.returns

    # ---- constant / abstract string evaluation -------------------------------------------
    def absval(self, e) -> S.AbsStr:
        if isinstance(e, A.StrLit):
            return S.exact(e.value)
        if isinstance(e, A.Var):
            return self.consts.get(e.name, S.UNKNOWN_STR)
        if isinstance(e, A.BinOp) and e.op == "+":
            return S.concat(self.absval(e.left), self.absval(e.right))
        if isinstance(e, A.Call) and e.func == "to_str" and len(e.args) == 1 \
                and isinstance(e.args[0], A.IntLit):
            return S.exact(str(e.args[0].value))
        return S.UNKNOWN_STR

    # ---- SQL -----------------------------------------------------------------------------
    def check_sql(self, c: A.Call, sql: S.AbsStr) -> None:
        if not sql.known:
            self.err("effect", "E_DYNAMIC_SQL", f"{c.func} needs the whole SQL statement as a "
                     "fixed string", c.args[0],
                     "Building SQL from variables allows SQL injection. Write the complete "
                     "query as one string literal.")
            return
        text = sql.exact.strip().rstrip(";").strip()
        if ";" in text:
            self.err("effect", "E_SQL_MULTI", f"{c.func} accepts exactly one SQL statement",
                     c.args[0], "Split it into separate calls.")
            return
        first = text.split(None, 1)[0].upper() if text else ""
        if c.func == "run_query" and first not in ("SELECT", "WITH"):
            self.err("effect", "E_SQL_NOT_READONLY",
                     f"run_query only runs read-only SELECT queries, not {first or 'empty SQL'}",
                     c.args[0], "Use update_db (effect WRITE_DB) for changes, if the user granted "
                                "WRITE_DB; otherwise remove the statement.")

    # ---- effects -------------------------------------------------------------------------
    def check_effects(self) -> None:
        permits = [p for p in self.plan.permits if p.name in EFFECTS]
        budget = _fmt_budget(self.plan.permits)
        for use, absval, node in self.uses:
            entries = [p for p in permits if p.name == use.effect]
            where = (" It sits inside a branch/loop that might not run, but SAPL checks the "
                     "worst case: every call site counts." if (use.in_branch or use.in_loop) else "")
            if not entries:
                use.reason = f"{use.effect} not in budget"
                self.err("effect", "E_EFFECT_NOT_PERMITTED",
                         f"{use.tool}(...) has effect {use.effect}, which is not in the permission "
                         f"budget {budget}.{where}", node,
                         f"Remove this call. The user has not granted {use.effect}, and a plan "
                         "cannot grant itself permissions.")
                continue
            kind = EFFECTS[use.effect]
            if kind is None:
                use.allowed, use.reason = True, f"{use.effect} granted"
                continue
            checks = [(S.check_path if kind == "path" else S.check_pattern)(absval, p.scope)
                      for p in entries]
            good = [ch for ch in checks if ch.ok]
            if good:
                best = min(good, key=lambda ch: ch.runtime_guard)
                use.allowed, use.runtime_guard, use.reason = True, best.runtime_guard, best.reason
                if use.tool == "send_email" and absval.known and not S.valid_email(absval.exact):
                    use.allowed = False
                    use.reason = "not a single valid e-mail address"
                    self.err("effect", "E_BAD_ADDRESS",
                             f"{absval.exact!r} is not a single valid e-mail address", node,
                             "Send to exactly one plain address such as name@corp.example.")
                continue
            use.reason = checks[0].reason
            scopes = ", ".join(_fmt_effect(p) for p in entries)
            param = TOOLS[use.tool].params[TOOLS[use.tool].scope_param].name
            noun = {"path": "paths", "to": "recipients", "url": "URLs"}.get(param, param)
            self.err("effect", "E_EFFECT_SCOPE",
                     f"{use.tool}: {param} {absval.show()} is outside the permitted scope "
                     f"{scopes} ({checks[0].reason}).{where}", node,
                     f"Only use {noun} allowed by {scopes}. The user has not permitted any others.")
        used = {u.effect for u, _, _ in self.uses}
        for p in permits:
            if p.name not in used:
                self.err("effect", "W_UNUSED_PERMISSION",
                         f"{_fmt_effect(p)} is in the budget but never used", p,
                         "Least privilege: drop permissions the plan does not need.", "warning")
        self.result.effects = [u for u, _, _ in self.uses]


def _param_ok(accepted: Ty, actual: Ty) -> bool:
    if accepted == ANY_LIST:
        return isinstance(actual, ListT) or actual == UNKNOWN
    return compatible(accepted, actual)


def _conversion_hint(want: Ty, got: Ty) -> str:
    if want == STR and got in (INT, BOOL):
        return "Convert with to_str(...)."
    if want == INT and got == STR:
        return "There is no str-to-int conversion; use len(...) if you meant a length."
    if want == INT and got in (ListT(STR), TABLE) or isinstance(got, ListT) and want == INT:
        return "Use len(...) to get a count."
    return ""


def _walk_stmts(stmts):
    for s in stmts:
        yield s
        if isinstance(s, A.If):
            yield from _walk_stmts(s.then_body)
            yield from _walk_stmts(s.else_body or [])
        elif isinstance(s, A.For):
            yield from _walk_stmts(s.body)


def analyze(plan: A.Plan, granted: list[A.Effect] | None = None) -> Analysis:
    return Analyzer(plan, granted).run()
