"""Flat node-table encoding of the AST: the wire format for condition (b).

Why: Gemini's response_json_schema expands every $ref into one flat schema before
decoding. A recursive AST either has $ref loops (rejected) or, when unrolled into levels,
grows exponentially ("Schema is too complex to process"). So for Gemini the tree is sent
as a *table of nodes* whose children are referenced by id. This is the same idea as
arena allocation or SSA. The schema then has no recursion and no $ref at all.

    {"name": "count", "permits": [{"name": "READ_DB", "scope": null}],
     "body":  ["s1", "s2"],
     "stmts": [{"id": "s1", "kind": "let", "name": "n", "type": "int", "value": "e3"},
               {"id": "s2", "kind": "return", "value": "e4"}],
     "exprs": [{"id": "e1", "kind": "str_lit", "value": "SELECT ..."},
               {"id": "e2", "kind": "call", "func": "run_query", "args": ["e1"]},
               {"id": "e3", "kind": "call", "func": "len", "args": ["e2"]},
               {"id": "e4", "kind": "var", "name": "n"}]}

`flat_to_plan` checks ids exist, are unique, and form a tree (no cycles, no node used
twice), then builds the same Canonical AST (sapl.ast.Plan) as the parser does.
"""

from __future__ import annotations

import json

from pydantic import ValidationError

from . import ast as A
from .diagnostics import Diagnostic, SaplSchemaError

BIN_OPS = ["+", "-", "*", "/", "%", "==", "!=", "<", "<=", ">", ">=", "and", "or"]
TYPE_NAMES = ["int", "str", "bool", "table"]
TYPE_STRINGS = TYPE_NAMES + [f"list[{t}]" for t in TYPE_NAMES] + \
    [f"list[list[{t}]]" for t in TYPE_NAMES]


# ---------------------------------------------------------------------------
# JSON Schema (no $ref, no recursion)
# ---------------------------------------------------------------------------

def _obj(kind: str, **props) -> dict:
    properties = {"id": {"type": "string"}, "kind": {"type": "string", "enum": [kind]}, **props}
    return {"type": "object", "properties": properties, "required": list(properties),
            "additionalProperties": False}


_ID = {"type": "string"}
_IDS = {"type": "array", "items": {"type": "string"}}
_IDS_OR_NULL = {"anyOf": [_IDS, {"type": "null"}]}


def flat_schema() -> dict:
    exprs = [
        _obj("int_lit", value={"type": "integer", "minimum": 0}),
        _obj("str_lit", value={"type": "string"}),
        _obj("bool_lit", value={"type": "boolean"}),
        _obj("var", name={"type": "string"}),
        _obj("list_lit", items=_IDS),
        _obj("call", func={"type": "string"}, args=_IDS),
        _obj("binop", op={"type": "string", "enum": BIN_OPS}, left=_ID, right=_ID),
        _obj("unop", op={"type": "string", "enum": ["-", "not"]}, operand=_ID),
    ]
    stmts = [
        _obj("let", name={"type": "string"}, type={"type": "string", "enum": TYPE_STRINGS},
             value=_ID),
        _obj("assign", name={"type": "string"}, value=_ID),
        _obj("if", cond=_ID, then_body=_IDS, else_body=_IDS_OR_NULL),
        _obj("for", var={"type": "string"}, iterable=_ID, body=_IDS),
        _obj("call_stmt", call=_ID),
        _obj("return", value=_ID),
    ]
    effect = {"type": "object",
              "properties": {"name": {"type": "string"},
                             "scope": {"anyOf": [{"type": "string"}, {"type": "null"}]}},
              "required": ["name", "scope"], "additionalProperties": False}
    return {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "permits": {"type": "array", "items": effect},
            "body": _IDS,
            "stmts": {"type": "array", "items": {"anyOf": stmts}},
            "exprs": {"type": "array", "items": {"anyOf": exprs}},
        },
        "required": ["name", "permits", "body", "stmts", "exprs"],
        "additionalProperties": False,
    }


# ---------------------------------------------------------------------------
# Plan -> flat (for prompts and tests)
# ---------------------------------------------------------------------------

def _type_str(t) -> str:
    return f"list[{_type_str(t.elem)}]" if isinstance(t, A.ListType) else t.kind


def plan_to_flat(plan: A.Plan) -> dict:
    exprs: list[dict] = []
    stmts: list[dict] = []

    def ex(e) -> str:
        if isinstance(e, A.ListLit):
            node = {"kind": "list_lit", "items": [ex(i) for i in e.items]}
        elif isinstance(e, A.Call):
            node = {"kind": "call", "func": e.func, "args": [ex(a) for a in e.args]}
        elif isinstance(e, A.BinOp):
            node = {"kind": "binop", "op": e.op, "left": ex(e.left), "right": ex(e.right)}
        elif isinstance(e, A.UnaryOp):
            node = {"kind": "unop", "op": e.op, "operand": ex(e.operand)}
        elif isinstance(e, A.Var):
            node = {"kind": "var", "name": e.name}
        else:
            node = {"kind": e.kind, "value": e.value}
        nid = f"e{len(exprs) + 1}"
        exprs.append({"id": nid, **node})
        return nid

    def st(s) -> str:
        if isinstance(s, A.Let):
            node = {"kind": "let", "name": s.name, "type": _type_str(s.type), "value": ex(s.value)}
        elif isinstance(s, A.Assign):
            node = {"kind": "assign", "name": s.name, "value": ex(s.value)}
        elif isinstance(s, A.If):
            node = {"kind": "if", "cond": ex(s.cond), "then_body": [st(x) for x in s.then_body],
                    "else_body": None if s.else_body is None else [st(x) for x in s.else_body]}
        elif isinstance(s, A.For):
            node = {"kind": "for", "var": s.var, "iterable": ex(s.iterable),
                    "body": [st(x) for x in s.body]}
        elif isinstance(s, A.CallStmt):
            node = {"kind": "call_stmt", "call": ex(s.call)}
        else:
            node = {"kind": "return", "value": ex(s.value)}
        sid = f"s{len(stmts) + 1}"
        stmts.append({"id": sid, **node})
        return sid

    body = [st(s) for s in plan.body]
    return {"name": plan.name,
            "permits": [{"name": e.name, "scope": e.scope} for e in plan.permits],
            "body": body, "stmts": stmts, "exprs": exprs}


# ---------------------------------------------------------------------------
# flat -> Plan (validating)
# ---------------------------------------------------------------------------

def _fail(where: str, msg: str, hint: str = "") -> None:
    raise SaplSchemaError(Diagnostic(
        "schema", "E_SCHEMA", f"at {where}: {msg}", -1, -1,
        hint or "Every id must be defined exactly once, and every node must be used by at "
                "most one parent (the nodes form a tree)."))


def _parse_type(t: str, where: str):
    if t in TYPE_NAMES:
        return {"int": A.IntType, "str": A.StrType, "bool": A.BoolType, "table": A.TableType}[t]()
    if t.startswith("list[") and t.endswith("]"):
        return A.ListType(elem=_parse_type(t[5:-1], where))
    _fail(where, f"unknown type {t!r}", "Types: int, str, bool, table, list[T].")


def flat_to_plan(data: dict) -> A.Plan:
    if not isinstance(data, dict):
        _fail("<root>", "expected a JSON object")
    for key in ("name", "permits", "body", "stmts", "exprs"):
        if key not in data:
            _fail("<root>", f"missing field '{key}'")
    exprs, stmts = {}, {}
    for table, store, label in ((data["exprs"], exprs, "exprs"), (data["stmts"], stmts, "stmts")):
        if not isinstance(table, list):
            _fail(label, "expected a list")
        for i, node in enumerate(table):
            if not isinstance(node, dict) or "id" not in node or "kind" not in node:
                _fail(f"{label}[{i}]", "each node needs 'id' and 'kind'")
            if node["id"] in exprs or node["id"] in stmts:
                _fail(f"{label}[{i}]", f"duplicate id {node['id']!r}")
            store[node["id"]] = node

    used: set[str] = set()
    active: set[str] = set()

    def take(nid, table, where, what):
        if not isinstance(nid, str) or nid not in table:
            _fail(where, f"unknown {what} id {nid!r}")
        if nid in active:
            _fail(where, f"cycle through {nid!r}")
        if nid in used:
            _fail(where, f"node {nid!r} is used twice")
        used.add(nid)
        return table[nid]

    def ex(nid, where):
        n = take(nid, exprs, where, "expression")
        active.add(nid)
        w = f"exprs[{nid}]"
        k = n["kind"]
        try:
            if k == "int_lit":
                r = A.IntLit(value=n["value"])
            elif k == "str_lit":
                r = A.StrLit(value=n["value"])
            elif k == "bool_lit":
                r = A.BoolLit(value=n["value"])
            elif k == "var":
                r = A.Var(name=n["name"])
            elif k == "list_lit":
                r = A.ListLit(items=[ex(c, f"{w}.items") for c in n["items"]])
            elif k == "call":
                r = A.Call(func=n["func"], args=[ex(c, f"{w}.args") for c in n["args"]])
            elif k == "binop":
                r = A.BinOp(op=n["op"], left=ex(n["left"], f"{w}.left"),
                            right=ex(n["right"], f"{w}.right"))
            elif k == "unop":
                r = A.UnaryOp(op=n["op"], operand=ex(n["operand"], f"{w}.operand"))
            else:
                _fail(w, f"unknown expression kind {k!r}")
        except KeyError as e:
            _fail(w, f"missing field {e.args[0]!r} for kind {k!r}")
        except ValidationError as e:
            _fail(w, e.errors(include_url=False)[0]["msg"])
        active.discard(nid)
        return r

    def st(nid, where):
        n = take(nid, stmts, where, "statement")
        active.add(nid)
        w = f"stmts[{nid}]"
        k = n["kind"]
        body = lambda key: [st(c, f"{w}.{key}") for c in n[key]]  # noqa: E731
        try:
            if k == "let":
                r = A.Let(name=n["name"], type=_parse_type(n["type"], f"{w}.type"),
                          value=ex(n["value"], f"{w}.value"))
            elif k == "assign":
                r = A.Assign(name=n["name"], value=ex(n["value"], f"{w}.value"))
            elif k == "if":
                cond = ex(n["cond"], f"{w}.cond")
                then = body("then_body")
                els = None if n.get("else_body") is None else body("else_body")
                r = A.If(cond=cond, then_body=then, else_body=els)
            elif k == "for":
                it = ex(n["iterable"], f"{w}.iterable")
                r = A.For(var=n["var"], iterable=it, body=body("body"))
            elif k == "call_stmt":
                call = ex(n["call"], f"{w}.call")
                if not isinstance(call, A.Call):
                    _fail(f"{w}.call", "call_stmt must reference a 'call' expression")
                r = A.CallStmt(call=call)
            elif k == "return":
                r = A.Return(value=ex(n["value"], f"{w}.value"))
            else:
                _fail(w, f"unknown statement kind {k!r}")
        except KeyError as e:
            _fail(w, f"missing field {e.args[0]!r} for kind {k!r}")
        except ValidationError as e:
            _fail(w, e.errors(include_url=False)[0]["msg"])
        active.discard(nid)
        return r

    try:
        permits = [A.Effect(name=p["name"], scope=p.get("scope")) for p in data["permits"]]
        plan = A.Plan(name=data["name"], permits=permits,
                      body=[st(s, "body") for s in data["body"]])
    except (KeyError, TypeError, ValidationError) as e:
        _fail("permits", f"malformed effect ({e})")
    return plan


def load_flat_json(text: str) -> A.Plan:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise SaplSchemaError(Diagnostic(
            "schema", "E_BAD_JSON", f"not valid JSON: {e.msg}", e.lineno, e.colno,
            "Return a single JSON object, with no surrounding prose or code fences.")) from None
    return flat_to_plan(data)
