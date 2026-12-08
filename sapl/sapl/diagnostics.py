"""Structured diagnostics shared by every phase (syntax, schema, type, effect).

The same shape is printed for humans and later sent back to Gemini in the
repair loop: {phase, error_code, message, line, column, hint}.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass
class Diagnostic:
    phase: str          # "syntax" | "schema" | "type" | "effect" | "runtime" | "llm"
    error_code: str     # e.g. E_UNEXPECTED_TOKEN
    message: str
    line: int = -1
    column: int = -1
    hint: str = ""
    severity: str = "error"   # "error" blocks execution; "warning" is informational

    def to_dict(self) -> dict:
        return asdict(self)

    def __str__(self) -> str:
        loc = f"line {self.line}, col {self.column}: " if self.line > 0 else ""
        tag = "warning " if self.severity == "warning" else ""
        text = f"{tag}[{self.phase}:{self.error_code}] {loc}{self.message}"
        return text + (f"\n  hint: {self.hint}" if self.hint else "")


class SaplError(Exception):
    """Base error carrying one Diagnostic and optional source context."""

    def __init__(self, diagnostic: Diagnostic, context: str = ""):
        self.diagnostic = diagnostic
        self.context = context
        super().__init__(str(diagnostic))


class SaplSyntaxError(SaplError):
    pass


class SaplSchemaError(SaplError):
    pass


class SaplRuntimeError(SaplError):
    pass


# Backwards-compatible name used in Milestone 1.
SyntaxDiagnostic = Diagnostic
