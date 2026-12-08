"""JSON AST -> Canonical AST (entry point for condition (b), schema-constrained output).

Gemini can be asked to emit a Plan as JSON that matches `plan_json_schema()`.
Even with a response schema, the output is validated again here. Any failure becomes
a structured `schema` diagnostic, in the same format the repair loop sends back.
"""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import ValidationError

from . import ast as A
from .diagnostics import Diagnostic, SaplSchemaError


def _path(loc) -> str:
    out = ""
    for part in loc:
        out += f"[{part}]" if isinstance(part, int) else (f".{part}" if out else str(part))
    return out or "<root>"


def load_plan_json(text: str) -> A.Plan:
    """Load a nested JSON AST, or a flat node table (condition b's wire format)."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise SaplSchemaError(Diagnostic(
            "schema", "E_BAD_JSON", f"not valid JSON: {e.msg}", e.lineno, e.colno,
            "Return a single JSON object for the Plan, with no surrounding prose or code fences.")) from None
    if isinstance(data, dict) and "exprs" in data and "stmts" in data:
        from .flat import flat_to_plan
        return flat_to_plan(data)
    try:
        return A.Plan.model_validate(data)
    except ValidationError as e:
        errs = e.errors(include_url=False)
        first = errs[0]
        where = _path(first["loc"])
        more = f" (+{len(errs) - 1} more)" if len(errs) > 1 else ""
        raise SaplSchemaError(Diagnostic(
            "schema", "E_SCHEMA", f"at {where}: {first['msg']}{more}", -1, -1,
            "Every node needs a valid 'kind' tag and all of its required fields; "
            "no extra fields are allowed.")) from None


def load_plan_json_file(path: str | Path) -> A.Plan:
    return load_plan_json(Path(path).read_text(encoding="utf-8"))
