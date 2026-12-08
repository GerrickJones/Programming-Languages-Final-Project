"""Canonical AST -> SAPL source (pretty-printer).

Guarantee (tested): parse(format_plan(plan)) == plan for every plan.
This is what lets us show a JSON AST from Gemini (condition b) as readable
SAPL, and it proves the parser and the AST agree with each other.

Parentheses are inserted only where precedence or associativity require them.
"""

from __future__ import annotations

import json

from . import ast as A

INDENT = "    "

# Binding strength; higher binds tighter. Mirrors grammar.lark exactly.
_PREC = {
    "or": 1, "and": 2,
    "==": 4, "!=": 4, "<": 4, "<=": 4, ">": 4, ">=": 4,
    "+": 5, "-": 5,
    "*": 6, "/": 6, "%": 6,
}
_NOT_PREC, _NEG_PREC, _ATOM_PREC = 3, 7, 8
_COMPARISON = 4


def _prec(e) -> int:
    if isinstance(e, A.BinOp):
        return _PREC[e.op]
    if isinstance(e, A.UnaryOp):
        return _NOT_PREC if e.op == "not" else _NEG_PREC
    return _ATOM_PREC


def quote(s: str) -> str:
    out = s.replace("\\", "\\\\").replace('"', '\\"')
    out = out.replace("\n", "\\n").replace("\t", "\\t").replace("\r", "\\r")
    return f'"{out}"'


def format_type(t) -> str:
    if isinstance(t, A.ListType):
        return f"list[{format_type(t.elem)}]"
    return t.kind


def format_expr(e) -> str:
    if isinstance(e, A.IntLit):
        return str(e.value)
    if isinstance(e, A.StrLit):
        return quote(e.value)
    if isinstance(e, A.BoolLit):
        return "true" if e.value else "false"
    if isinstance(e, A.Var):
        return e.name
    if isinstance(e, A.ListLit):
        return "[" + ", ".join(format_expr(i) for i in e.items) + "]"
    if isinstance(e, A.Call):
        return f"{e.func}(" + ", ".join(format_expr(a) for a in e.args) + ")"
    if isinstance(e, A.UnaryOp):
        p = _prec(e)
        inner = format_expr(e.operand)
        if _prec(e.operand) < p:
            inner = f"({inner})"
        if e.op == "not":
            return f"not {inner}"
        # avoid "--x" ambiguity for readers; both parse the same anyway
        return f"-{inner}" if not inner.startswith("-") else f"-({inner})"
    if isinstance(e, A.BinOp):
        p = _prec(e)
        left, right = format_expr(e.left), format_expr(e.right)
        if p == _COMPARISON:          # non-associative: parenthesise any comparison child
            if _prec(e.left) <= p:
                left = f"({left})"
            if _prec(e.right) <= p:
                right = f"({right})"
        else:                         # left-associative
            if _prec(e.left) < p:
                left = f"({left})"
            if _prec(e.right) <= p:
                right = f"({right})"
        return f"{left} {e.op} {right}"
    raise TypeError(f"not an expression: {e!r}")


def _format_block(body, depth: int) -> list[str]:
    lines: list[str] = []
    for s in body:
        lines.extend(format_stmt(s, depth))
    return lines


def format_stmt(s, depth: int = 0) -> list[str]:
    pad = INDENT * depth
    if isinstance(s, A.Let):
        return [f"{pad}let {s.name}: {format_type(s.type)} = {format_expr(s.value)};"]
    if isinstance(s, A.Assign):
        return [f"{pad}{s.name} = {format_expr(s.value)};"]
    if isinstance(s, A.CallStmt):
        return [f"{pad}{format_expr(s.call)};"]
    if isinstance(s, A.Return):
        return [f"{pad}return {format_expr(s.value)};"]
    if isinstance(s, A.For):
        return ([f"{pad}for {s.var} in {format_expr(s.iterable)} {{"]
                + _format_block(s.body, depth + 1) + [f"{pad}}}"])
    if isinstance(s, A.If):
        lines = [f"{pad}if {format_expr(s.cond)} {{"] + _format_block(s.then_body, depth + 1)
        node = s
        while node.else_body is not None:
            eb = node.else_body
            if len(eb) == 1 and isinstance(eb[0], A.If):   # print as `else if`
                node = eb[0]
                lines.append(f"{pad}}} else if {format_expr(node.cond)} {{")
                lines += _format_block(node.then_body, depth + 1)
            else:
                lines.append(f"{pad}}} else {{")
                lines += _format_block(eb, depth + 1)
                break
        lines.append(f"{pad}}}")
        return lines
    raise TypeError(f"not a statement: {s!r}")


def format_effect(e: A.Effect) -> str:
    return e.name if e.scope is None else f"{e.name}({quote(e.scope)})"


def format_plan(plan: A.Plan) -> str:
    lines = [f"plan {quote(plan.name)}",
             "permits { " + ", ".join(format_effect(e) for e in plan.permits) + " }"
             if plan.permits else "permits { }",
             ""]
    lines += _format_block(plan.body, 0)
    return "\n".join(lines) + "\n"


def to_json(plan: A.Plan, indent: int | None = 2) -> str:
    return plan.model_dump_json(indent=indent)


def schema_json(indent: int = 2) -> str:
    return json.dumps(A.plan_json_schema(), indent=indent)
