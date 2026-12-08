"""Semantic types used by the analyzer (separate from the syntactic TypeNode in sapl.ast).

    INT, STR, BOOL, TABLE   base types
    ListT(elem)             list[elem]; ListT(None) is the type of `[]` (element not known yet)
    NONE                    result of a tool used only for its effect (not writable in source)
    UNKNOWN                 produced after an error; compatible with everything, so one
                            mistake does not cause a cascade of follow-on errors
"""

from __future__ import annotations

from dataclasses import dataclass

from . import ast as A


@dataclass(frozen=True)
class Base:
    name: str

    def __str__(self) -> str:
        return self.name


@dataclass(frozen=True)
class ListT:
    elem: "Ty | None"

    def __str__(self) -> str:
        return f"list[{self.elem if self.elem is not None else '?'}]"


Ty = Base | ListT

INT, STR, BOOL, TABLE = Base("int"), Base("str"), Base("bool"), Base("table")
NONE, UNKNOWN = Base("none"), Base("unknown")


def from_node(t) -> Ty:
    if isinstance(t, A.ListType):
        return ListT(from_node(t.elem))
    return {"int": INT, "str": STR, "bool": BOOL, "table": TABLE}[t.kind]


def compatible(expected: Ty, actual: Ty) -> bool:
    """Can a value of type `actual` be stored where `expected` is required?"""
    if expected == UNKNOWN or actual == UNKNOWN:
        return True
    if isinstance(expected, ListT) and isinstance(actual, ListT):
        if expected.elem is None or actual.elem is None:
            return True
        return compatible(expected.elem, actual.elem)
    return expected == actual


def join(a: Ty, b: Ty) -> Ty | None:
    """Common type of two list items (None if incompatible)."""
    if a == UNKNOWN:
        return b
    if b == UNKNOWN:
        return a
    if isinstance(a, ListT) and isinstance(b, ListT):
        if a.elem is None:
            return b
        if b.elem is None:
            return a
        inner = join(a.elem, b.elem)
        return None if inner is None else ListT(inner)
    return a if a == b else None
