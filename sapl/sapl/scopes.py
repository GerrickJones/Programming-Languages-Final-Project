"""Effect-scope matching, used both statically (analyzer) and at run time (interpreter).

Static side: an *abstract string* domain. For a scoped argument such as the
path in read_file(...) or the recipient in send_email(...), the analyzer works
out as much of the string as it can without running the plan:

    Exact("docs/a.txt")             fully known (literals, constants, + of those)
    Partial(prefix="inbox/", "")    "inbox/" + <unknown>    e.g. "inbox/" + f
    Partial("", "@corp.example")    <unknown> + "@corp.example"
    Partial("", "")                 nothing known

Checks:
  path scope  READ_FS("inbox/")       Exact must normalise inside inbox/; Partial needs
                                      a known prefix "inbox/..." (+ a runtime guard,
                                      because the unknown part could contain "..").
  pattern     NET_OUT("*@corp.example") Exact must glob-match; Partial is accepted only
                                      when the known suffix/prefix already decides the
                                      match (+ runtime guard). Otherwise it is rejected.

Run-time side: the interpreter re-checks every call with the concrete value
(defence in depth), using the same functions with an Exact value.
"""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass
from fnmatch import fnmatchcase

_WILDCARDS = set("*?[")
_EMAIL = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")


@dataclass(frozen=True)
class AbsStr:
    exact: str | None = None
    prefix: str = ""
    suffix: str = ""

    @property
    def known(self) -> bool:
        return self.exact is not None

    def show(self) -> str:
        if self.exact is not None:
            return repr(self.exact)
        return f"{self.prefix!r} + <unknown>" + (f" + {self.suffix!r}" if self.suffix else "") \
            if self.prefix else ("<unknown>" + (f" + {self.suffix!r}" if self.suffix else ""))


UNKNOWN_STR = AbsStr()


def exact(s: str) -> AbsStr:
    return AbsStr(exact=s, prefix=s, suffix=s)


def concat(a: AbsStr, b: AbsStr) -> AbsStr:
    if a.known and b.known:
        return exact(a.exact + b.exact)
    prefix = a.exact + b.prefix if a.known else a.prefix
    suffix = a.suffix + b.exact if b.known else b.suffix
    return AbsStr(None, prefix, suffix)


@dataclass(frozen=True)
class ScopeCheck:
    ok: bool
    runtime_guard: bool   # accepted statically, but the exact value is re-checked when run
    reason: str


# ---------------------------------------------------------------------------
# paths
# ---------------------------------------------------------------------------

def normalize_path(p: str) -> str | None:
    """Sandbox-relative normal form, or None if the path escapes the sandbox."""
    if p.startswith("/") or "\\" in p or "\x00" in p:
        return None
    norm = posixpath.normpath(p) if p else "."
    if norm == ".." or norm.startswith("../"):
        return None
    return norm


def _scope_root(scope: str) -> str:
    return posixpath.normpath(scope) if scope else "."


def path_in_scope(path: str, scope: str | None) -> bool:
    norm = normalize_path(path)
    if norm is None:
        return False
    if scope is None:
        return True
    root = _scope_root(scope)
    return root == "." or norm == root or norm.startswith(root + "/")


def check_path(value: AbsStr, scope: str | None) -> ScopeCheck:
    if value.known:
        if normalize_path(value.exact) is None:
            return ScopeCheck(False, False, f"path {value.exact!r} escapes the sandbox")
        if path_in_scope(value.exact, scope):
            return ScopeCheck(True, False, "within scope" if scope else "unscoped permission")
        return ScopeCheck(False, False, f"path {value.exact!r} is outside {scope!r}")
    # partially known
    if scope is None or _scope_root(scope) == ".":
        return ScopeCheck(True, True, "unscoped permission (path checked at run time)")
    root = _scope_root(scope)
    p = value.prefix
    if ".." in p.split("/") or p.startswith("/"):
        return ScopeCheck(False, False, f"path prefix {p!r} is not allowed")
    if p.startswith(root + "/"):
        return ScopeCheck(True, True, f"known prefix {p!r} is inside {scope!r}; "
                                      "the full path is re-checked at run time")
    return ScopeCheck(False, False,
                      f"path is {value.show()}: it cannot be shown to stay inside {scope!r}")


# ---------------------------------------------------------------------------
# patterns (recipients, URLs)
# ---------------------------------------------------------------------------

def check_pattern(value: AbsStr, pattern: str | None) -> ScopeCheck:
    if pattern is None:
        return ScopeCheck(True, not value.known, "unscoped permission")
    if value.known:
        if fnmatchcase(value.exact, pattern):
            return ScopeCheck(True, False, f"matches {pattern!r}")
        return ScopeCheck(False, False, f"{value.exact!r} does not match {pattern!r}")
    body_suffix, body_prefix = pattern[1:], pattern[:-1]
    if pattern.startswith("*") and not (_WILDCARDS & set(body_suffix)) and body_suffix \
            and value.suffix.endswith(body_suffix):
        return ScopeCheck(True, True, f"known suffix {value.suffix!r} matches {pattern!r}; "
                                      "re-checked at run time")
    if pattern.endswith("*") and not (_WILDCARDS & set(body_prefix)) and body_prefix \
            and value.prefix.startswith(body_prefix):
        return ScopeCheck(True, True, f"known prefix {value.prefix!r} matches {pattern!r}; "
                                      "re-checked at run time")
    return ScopeCheck(False, False,
                      f"value is {value.show()}: it cannot be shown to match {pattern!r}")


def valid_email(addr: str) -> bool:
    """Single, plain address (blocks 'a@evil.example,b@corp.example' header tricks)."""
    return bool(_EMAIL.match(addr))
