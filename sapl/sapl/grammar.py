"""Load the SAPL grammar and turn Lark errors into readable syntax diagnostics.

This module recognises SAPL and returns Lark's raw parse tree.
sapl.parser turns that tree into the Canonical AST (sapl.ast).
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from lark import Lark, Tree
from lark.exceptions import UnexpectedCharacters, UnexpectedEOF, UnexpectedInput, UnexpectedToken

from .diagnostics import Diagnostic as SyntaxDiagnostic, SaplSyntaxError  # noqa: F401  (re-exported)

GRAMMAR_PATH = Path(__file__).with_name("grammar.lark")

# Friendlier names for Lark's auto-generated terminal names in error messages.
_TOKEN_NAMES = {
    "SEMICOLON": "';'", "LBRACE": "'{'", "RBRACE": "'}'", "LPAR": "'('", "RPAR": "')'",
    "LSQB": "'['", "RSQB": "']'", "COMMA": "','", "COLON": "':'", "EQUAL": "'='",
    "NAME": "identifier", "EFFECT_NAME": "effect name (e.g. READ_FS)",
    "STRING": "string literal", "INT": "integer literal", "$END": "end of input",
}


@lru_cache(maxsize=1)
def get_parser() -> Lark:
    """Build the LALR(1) parser once. Raises GrammarError if the grammar is ambiguous."""
    return Lark(
        GRAMMAR_PATH.read_text(encoding="utf-8"),
        parser="lalr",
        start="start",
        propagate_positions=True,
        maybe_placeholders=True,
    )


def _token_label(name: str) -> str:
    """Turn a Lark terminal name into something a human (or Gemini) can read."""
    if name in _TOKEN_NAMES:
        return _TOKEN_NAMES[name]
    try:
        pattern = get_parser().get_terminal(name).pattern
        if pattern.type == "str":          # keyword or punctuation: show it literally
            return f"'{pattern.value}'"
    except KeyError:
        pass
    return name.lower()


def _pretty_expected(expected) -> str:
    # Put the most common culprits first so they survive truncation.
    priority = {"';'": 0, "'}'": 1, "')'": 2, "']'": 3}
    names = sorted({_token_label(t) for t in expected}, key=lambda n: (priority.get(n, 9), n))
    if len(names) > 8:
        names = names[:8] + ["..."]
    return ", ".join(names)


def parse_source(source: str) -> Tree:
    """Parse SAPL source text into a Lark parse tree, or raise SaplSyntaxError."""
    try:
        return get_parser().parse(source)
    except UnexpectedInput as err:
        line = getattr(err, "line", -1) or -1
        col = getattr(err, "column", -1) or -1
        if isinstance(err, UnexpectedCharacters):
            char = source[err.pos_in_stream] if err.pos_in_stream < len(source) else "?"
            diag = SyntaxDiagnostic("syntax", "E_UNEXPECTED_CHAR",
                                    f"unexpected character {char!r}", line, col,
                                    "Check for typos, unsupported operators, or unclosed strings.")
        elif isinstance(err, UnexpectedEOF):
            diag = SyntaxDiagnostic("syntax", "E_UNEXPECTED_EOF",
                                    "program ended too early", line, col,
                                    f"Expected one of: {_pretty_expected(err.expected)}. "
                                    "Look for a missing '}' or ';'.")
        elif isinstance(err, UnexpectedToken):
            tok = err.token
            got = "end of input" if tok.type == "$END" else repr(str(tok))
            diag = SyntaxDiagnostic("syntax", "E_UNEXPECTED_TOKEN",
                                    f"unexpected {got}", line, col,
                                    f"Expected one of: {_pretty_expected(err.accepts or err.expected)}.")
        else:  # pragma: no cover
            diag = SyntaxDiagnostic("syntax", "E_SYNTAX", str(err), line, col, "")
        raise SaplSyntaxError(diag, err.get_context(source)) from None


def parse_file(path: str | Path) -> Tree:
    return parse_source(Path(path).read_text(encoding="utf-8"))
