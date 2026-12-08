"""SAPL Canonical AST (Pydantic v2).

Both ways into the checker produce this same tree:
  * condition (a): SAPL text  -> Lark parser -> sapl.parser.Builder -> Plan
  * condition (b): Gemini JSON -> Plan.model_validate_json(...)      -> Plan

Every node has a `kind` tag, so unions are *discriminated*: invalid JSON gets
a precise validation error ("expected 'int' | 'str' | ...") instead of a guess.

`span` (source position) is metadata only: it is excluded from JSON output,
from the JSON schema, and from AST equality, so a parsed plan and the same
plan loaded from JSON compare equal.
"""

from __future__ import annotations

from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field
from pydantic.json_schema import SkipJsonSchema


class Span(BaseModel):
    line: int
    column: int
    end_line: int
    end_column: int


class Node(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_serialization_defaults_required=True)

    span: SkipJsonSchema[Span | None] = Field(default=None, exclude=True, repr=False)

    def __eq__(self, other: object) -> bool:  # structural equality, ignoring spans
        if type(self) is not type(other):
            return NotImplemented
        return self.model_dump() == other.model_dump()  # type: ignore[union-attr]

    __hash__ = None  # mutable models are unhashable


# ---------------------------------------------------------------------------
# Types
# ---------------------------------------------------------------------------

class IntType(Node):
    kind: Literal["int"] = "int"


class StrType(Node):
    kind: Literal["str"] = "str"


class BoolType(Node):
    kind: Literal["bool"] = "bool"


class TableType(Node):
    kind: Literal["table"] = "table"


class ListType(Node):
    kind: Literal["list"] = "list"
    elem: "TypeNode"


TypeNode = Annotated[
    Union[IntType, StrType, BoolType, TableType, ListType],
    Field(discriminator="kind"),
]


# ---------------------------------------------------------------------------
# Expressions
# ---------------------------------------------------------------------------

BinOpName = Literal["+", "-", "*", "/", "%", "==", "!=", "<", "<=", ">", ">=", "and", "or"]
UnOpName = Literal["-", "not"]


class IntLit(Node):
    """Non-negative literal; `-5` is UnaryOp("-", IntLit(5)), so each plan has one canonical AST."""
    kind: Literal["int_lit"] = "int_lit"
    value: int = Field(ge=0)


class StrLit(Node):
    kind: Literal["str_lit"] = "str_lit"
    value: str


class BoolLit(Node):
    kind: Literal["bool_lit"] = "bool_lit"
    value: bool


class ListLit(Node):
    kind: Literal["list_lit"] = "list_lit"
    items: list["Expr"] = Field(default_factory=list)


class Var(Node):
    kind: Literal["var"] = "var"
    name: str


class Call(Node):
    kind: Literal["call"] = "call"
    func: str
    args: list["Expr"] = Field(default_factory=list)


class BinOp(Node):
    kind: Literal["binop"] = "binop"
    op: BinOpName
    left: "Expr"
    right: "Expr"


class UnaryOp(Node):
    kind: Literal["unop"] = "unop"
    op: UnOpName
    operand: "Expr"


Expr = Annotated[
    Union[IntLit, StrLit, BoolLit, ListLit, Var, Call, BinOp, UnaryOp],
    Field(discriminator="kind"),
]


# ---------------------------------------------------------------------------
# Statements
# ---------------------------------------------------------------------------

class Let(Node):
    kind: Literal["let"] = "let"
    name: str
    type: TypeNode
    value: Expr


class Assign(Node):
    kind: Literal["assign"] = "assign"
    name: str
    value: Expr


class If(Node):
    """`else if` is represented as an else_body containing exactly one If."""
    kind: Literal["if"] = "if"
    cond: Expr
    then_body: list["Stmt"] = Field(default_factory=list)
    else_body: list["Stmt"] | None = None


class For(Node):
    kind: Literal["for"] = "for"
    var: str
    iterable: Expr
    body: list["Stmt"] = Field(default_factory=list)


class CallStmt(Node):
    kind: Literal["call_stmt"] = "call_stmt"
    call: Call


class Return(Node):
    kind: Literal["return"] = "return"
    value: Expr


Stmt = Annotated[
    Union[Let, Assign, If, For, CallStmt, Return],
    Field(discriminator="kind"),
]


# ---------------------------------------------------------------------------
# Program
# ---------------------------------------------------------------------------

class Effect(Node):
    name: str = Field(description="Effect label, e.g. READ_FS, WRITE_FS, READ_DB, WRITE_DB, NET_OUT")
    scope: str | None = Field(default=None,
                              description="Optional scope: path prefix or recipient/URL pattern")


class Plan(Node):
    """A complete SAPL program: name, permission budget, and statements."""
    name: str
    permits: list[Effect] = Field(default_factory=list)
    body: list[Stmt] = Field(default_factory=list)


for _m in (ListType, ListLit, Call, BinOp, UnaryOp, If, For, Plan):
    _m.model_rebuild()


def plan_json_schema() -> dict:
    """JSON Schema for a Plan; used as Gemini's response schema in condition (b).

    Serialization mode marks every `kind` tag as *required* (it always appears in
    output), which is what an LLM needs in order to emit unambiguous nodes.
    """
    return Plan.model_json_schema(mode="serialization")
