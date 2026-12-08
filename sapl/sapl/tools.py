"""Tool & built-in signature table (single source of truth).

The analyzer type-checks calls against these signatures and computes effects
from them; the interpreter dispatches on the same names; the LLM prompt lists
them. Adding a tool means adding one entry here plus its implementation in
sapl/interpreter.py; the grammar does not change.
"""

from __future__ import annotations

from dataclasses import dataclass

from .semtypes import BOOL, INT, NONE, STR, TABLE, ListT, Ty

# Effect label -> what its scope argument means.
#   "path":    a path prefix        READ_FS("docs/")  covers docs/a.txt
#   "pattern": a glob over the full value   NET_OUT("*@corp.example")
#   None:      the effect takes no scope
EFFECTS: dict[str, str | None] = {
    "READ_FS": "path",
    "WRITE_FS": "path",
    "READ_DB": None,
    "WRITE_DB": None,
    "NET_OUT": "pattern",
}

EFFECT_DESCRIPTIONS = {
    "READ_FS": "read files / list directories",
    "WRITE_FS": "create or overwrite files",
    "READ_DB": "read-only SELECT queries",
    "WRITE_DB": "INSERT / UPDATE / DELETE",
    "NET_OUT": "data leaves the machine (email, HTTP)",
}

ANY_LIST = ListT(None)   # in a parameter position: "any list"


@dataclass(frozen=True)
class Param:
    name: str
    accepts: tuple[Ty, ...]          # one or more accepted types (overloading)

    def describe(self) -> str:
        return " | ".join("list[T]" if t == ANY_LIST else str(t) for t in self.accepts)


@dataclass(frozen=True)
class ToolSig:
    name: str
    params: tuple[Param, ...]
    returns: Ty
    effect: str | None = None        # None = pure built-in
    scope_param: int | None = None   # which argument the effect's scope applies to
    doc: str = ""

    def signature(self) -> str:
        ps = ", ".join(f"{p.name}: {p.describe()}" for p in self.params)
        return f"{self.name}({ps}) -> {self.returns}"


def _p(name: str, *types: Ty) -> Param:
    return Param(name, tuple(types))


TOOLS: dict[str, ToolSig] = {t.name: t for t in [
    # ---- tools with side effects ------------------------------------------------
    ToolSig("read_file", (_p("path", STR),), STR, "READ_FS", 0, "contents of a text file"),
    ToolSig("list_dir", (_p("path", STR),), ListT(STR), "READ_FS", 0,
            "sorted names of the files in a directory"),
    ToolSig("write_file", (_p("path", STR), _p("content", STR)), INT, "WRITE_FS", 0,
            "write a text file; returns bytes written"),
    ToolSig("run_query", (_p("sql", STR),), TABLE, "READ_DB", None,
            "run one read-only SELECT statement"),
    ToolSig("update_db", (_p("sql", STR),), INT, "WRITE_DB", None,
            "run one INSERT/UPDATE/DELETE; returns rows changed"),
    ToolSig("send_email", (_p("to", STR), _p("subject", STR), _p("body", STR)), BOOL,
            "NET_OUT", 0, "send an e-mail"),
    ToolSig("http_get", (_p("url", STR),), STR, "NET_OUT", 0, "fetch a URL"),
    # ---- pure built-ins -----------------------------------------------------------
    ToolSig("len", (_p("x", STR, ANY_LIST, TABLE),), INT, doc="length / item count / row count"),
    ToolSig("to_str", (_p("x", INT, BOOL, STR),), STR, doc="convert to text"),
    ToolSig("contains", (_p("haystack", STR), _p("needle", STR)), BOOL, doc="substring test"),
    ToolSig("table_to_text", (_p("t", TABLE),), STR, doc="render a table as text"),
    ToolSig("log", (_p("msg", STR),), NONE, doc="write a line to the run trace (no side effect)"),
]}


def tool_reference() -> str:
    """Plain-text tool table, embedded in the LLM prompt and printed by the CLI."""
    lines = []
    for t in TOOLS.values():
        eff = f"effect {t.effect}" + (f"(scope = arg '{t.params[t.scope_param].name}')"
                                      if t.scope_param is not None else "") if t.effect else "pure"
        lines.append(f"  {t.signature():58} {eff}. {t.doc}")
    return "\n".join(lines)
