"""SAPL source text -> Canonical AST.

    from sapl.parser import parse
    plan = parse(source)          # -> sapl.ast.Plan, or raises SaplSyntaxError

Lark produces a parse tree (sapl.grammar). The Builder below is a Lark
Transformer that walks the tree bottom-up and hydrates Pydantic AST nodes,
attaching a source Span to every node so later phases can report line/column.
"""

from __future__ import annotations

from pathlib import Path

from lark import Token, Transformer, v_args
from lark.tree import Meta

from . import ast as A
from .diagnostics import Diagnostic, SaplSyntaxError
from .grammar import parse_source

_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\"}


class _EscapeError(Exception):
    def __init__(self, char: str, offset: int):
        self.char, self.offset = char, offset


def unescape_string(literal: str) -> str:
    """Turn a STRING token (with quotes) into its Python value."""
    body, out, i = literal[1:-1], [], 0
    while i < len(body):
        c = body[i]
        if c == "\\":
            nxt = body[i + 1]
            if nxt not in _ESCAPES:
                raise _EscapeError(nxt, i + 1)
            out.append(_ESCAPES[nxt])
            i += 2
        else:
            out.append(c)
            i += 1
    return "".join(out)


def _span_of(item) -> A.Span | None:
    if isinstance(item, Token):
        return A.Span(line=item.line, column=item.column,
                      end_line=item.end_line, end_column=item.end_column)
    if isinstance(item, Meta) and not item.empty:
        return A.Span(line=item.line, column=item.column,
                      end_line=item.end_line, end_column=item.end_column)
    return None


@v_args(meta=True)
class Builder(Transformer):
    """Lark parse tree -> sapl.ast nodes. Method names match grammar rule/alias names."""

    # ---- helpers -------------------------------------------------------------
    @staticmethod
    def _at(node: A.Node, meta_or_tok) -> A.Node:
        node.span = _span_of(meta_or_tok)
        return node

    @staticmethod
    def _string(tok: Token) -> str:
        try:
            return unescape_string(str(tok))
        except _EscapeError as e:
            raise SaplSyntaxError(Diagnostic(
                "syntax", "E_BAD_ESCAPE", f"unknown escape sequence '\\{e.char}' in string",
                tok.line, tok.column + e.offset,
                'Supported escapes: \\n \\t \\r \\" \\\\')) from None

    def _binop(self, op: str, meta, children):
        left, right = children
        return self._at(A.BinOp(op=op, left=left, right=right), meta)

    # ---- program -------------------------------------------------------------
    def start(self, meta, children):
        return children[0]

    def plan(self, meta, children):
        name_tok, permits, *body = children
        return self._at(A.Plan(name=self._string(name_tok), permits=permits, body=body), meta)

    def permits(self, meta, children):
        return [c for c in children if c is not None]

    def effect(self, meta, children):
        name_tok, scope_tok = children
        scope = self._string(scope_tok) if scope_tok is not None else None
        return self._at(A.Effect(name=str(name_tok), scope=scope), meta)

    # ---- statements ----------------------------------------------------------
    def let_stmt(self, meta, children):
        name, ty, value = children
        return self._at(A.Let(name=str(name), type=ty, value=value), meta)

    def assign_stmt(self, meta, children):
        name, value = children
        return self._at(A.Assign(name=str(name), value=value), meta)

    def call_stmt(self, meta, children):
        return self._at(A.CallStmt(call=children[0]), meta)

    def return_stmt(self, meta, children):
        return self._at(A.Return(value=children[0]), meta)

    def if_stmt(self, meta, children):
        cond, then_body, else_body = children
        return self._at(A.If(cond=cond, then_body=then_body, else_body=else_body), meta)

    def else_clause(self, meta, children):
        (inner,) = children
        return inner if isinstance(inner, list) else [inner]  # block, or a nested `else if`

    def for_stmt(self, meta, children):
        var, iterable, body = children
        return self._at(A.For(var=str(var), iterable=iterable, body=body), meta)

    def block(self, meta, children):
        return list(children)

    # ---- types ---------------------------------------------------------------
    def int_type(self, meta, _):   return self._at(A.IntType(), meta)
    def str_type(self, meta, _):   return self._at(A.StrType(), meta)
    def bool_type(self, meta, _):  return self._at(A.BoolType(), meta)
    def table_type(self, meta, _): return self._at(A.TableType(), meta)

    def list_type(self, meta, children):
        return self._at(A.ListType(elem=children[0]), meta)

    # ---- literals & atoms ----------------------------------------------------
    def int_lit(self, meta, children):
        return self._at(A.IntLit(value=int(children[0])), meta)

    def str_lit(self, meta, children):
        return self._at(A.StrLit(value=self._string(children[0])), meta)

    def true_lit(self, meta, _):
        return self._at(A.BoolLit(value=True), meta)

    def false_lit(self, meta, _):
        return self._at(A.BoolLit(value=False), meta)

    def var(self, meta, children):
        return self._at(A.Var(name=str(children[0])), meta)

    def list_lit(self, meta, children):
        (args,) = children
        return self._at(A.ListLit(items=args or []), meta)

    def call(self, meta, children):
        name, args = children
        return self._at(A.Call(func=str(name), args=args or []), meta)

    def args(self, meta, children):
        return list(children)

    # ---- operators -----------------------------------------------------------
    def or_op(self, meta, c):  return self._binop("or", meta, c)
    def and_op(self, meta, c): return self._binop("and", meta, c)
    def eq(self, meta, c):     return self._binop("==", meta, c)
    def ne(self, meta, c):     return self._binop("!=", meta, c)
    def lt(self, meta, c):     return self._binop("<", meta, c)
    def le(self, meta, c):     return self._binop("<=", meta, c)
    def gt(self, meta, c):     return self._binop(">", meta, c)
    def ge(self, meta, c):     return self._binop(">=", meta, c)
    def add(self, meta, c):    return self._binop("+", meta, c)
    def sub(self, meta, c):    return self._binop("-", meta, c)
    def mul(self, meta, c):    return self._binop("*", meta, c)
    def div(self, meta, c):    return self._binop("/", meta, c)
    def mod(self, meta, c):    return self._binop("%", meta, c)

    def not_op(self, meta, children):
        return self._at(A.UnaryOp(op="not", operand=children[0]), meta)

    def neg(self, meta, children):
        return self._at(A.UnaryOp(op="-", operand=children[0]), meta)


def parse(source: str) -> A.Plan:
    """Parse SAPL source into a Canonical AST Plan (raises SaplSyntaxError)."""
    tree = parse_source(source)
    try:
        return Builder().transform(tree)
    except Exception as err:  # Lark wraps transformer errors in VisitError
        inner = getattr(err, "orig_exc", err)
        if isinstance(inner, SaplSyntaxError):
            raise inner from None
        raise


def parse_file(path: str | Path) -> A.Plan:
    return parse(Path(path).read_text(encoding="utf-8"))
