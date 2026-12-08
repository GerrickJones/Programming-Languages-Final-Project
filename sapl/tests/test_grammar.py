"""Milestone 1 tests: the grammar loads, accepts the 10 examples, rejects bad syntax,
and produces parse trees with the intended precedence and structure."""

from pathlib import Path

import pytest
from lark import Tree

from sapl.grammar import SaplSyntaxError, get_parser, parse_file, parse_source

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = sorted((ROOT / "examples").glob("*.sapl"))
INVALID = sorted((ROOT / "examples" / "invalid_syntax").glob("*.sapl"))


def wrap(body: str, permits: str = "") -> str:
    return f'plan "t"\npermits {{ {permits} }}\n{body}'


def first_stmt(src: str) -> Tree:
    plan = parse_source(src).children[0]
    return plan.children[2]  # [STRING, permits, stmt0, ...]


def let_value(expr_src: str, ty: str = "int") -> Tree:
    return first_stmt(wrap(f"let x: {ty} = {expr_src};")).children[2]


# --- grammar itself -------------------------------------------------------------

def test_grammar_is_lalr1_without_conflicts():
    # Lark raises GrammarError on any LALR conflict, so building == unambiguous.
    assert get_parser() is not None


def test_there_are_exactly_ten_examples():
    assert len(EXAMPLES) == 10


# --- examples -------------------------------------------------------------------

@pytest.mark.parametrize("path", EXAMPLES, ids=lambda p: p.name)
def test_every_example_parses(path):
    tree = parse_file(path)
    assert tree.data == "start"


@pytest.mark.parametrize("path", EXAMPLES, ids=lambda p: p.name)
def test_every_example_declares_expected_verdict(path):
    first = path.read_text().splitlines()[0]
    assert first.startswith("# EXPECT: ACCEPT") or first.startswith("# EXPECT: REJECT")


@pytest.mark.parametrize("path", INVALID, ids=lambda p: p.name)
def test_invalid_programs_are_rejected_with_diagnostic(path):
    with pytest.raises(SaplSyntaxError) as exc:
        parse_file(path)
    d = exc.value.diagnostic
    assert d.phase == "syntax"
    assert d.error_code.startswith("E_")
    assert d.line > 0 and d.column > 0
    assert d.hint


# --- structure & precedence -----------------------------------------------------

def test_mul_binds_tighter_than_add():
    t = let_value("1 + 2 * 3")
    assert t.data == "add"
    assert t.children[1].data == "mul"


def test_subtraction_is_left_associative():
    t = let_value("10 - 3 - 2")        # (10 - 3) - 2
    assert t.data == "sub"
    assert t.children[0].data == "sub"


def test_and_binds_tighter_than_or():
    t = let_value("true or false and true", "bool")
    assert t.data == "or_op"
    assert t.children[1].data == "and_op"


def test_comparison_binds_looser_than_arithmetic():
    t = let_value("1 + 1 == 2", "bool")
    assert t.data == "eq"
    assert t.children[0].data == "add"


def test_parentheses_override_precedence():
    t = let_value("(1 + 2) * 3")
    assert t.data == "mul"
    assert t.children[0].data == "add"


def test_unary_minus_and_not():
    assert let_value("-5").data == "neg"
    assert let_value("not true", "bool").data == "not_op"


def test_list_type_and_literal():
    s = first_stmt(wrap('let xs: list[str] = ["a", "b"];'))
    assert s.children[1].data == "list_type"
    assert s.children[1].children[0].data == "str_type"
    assert s.children[2].data == "list_lit"


def test_nested_list_type():
    s = first_stmt(wrap("let xss: list[list[int]] = [[1], [2, 3]];"))
    assert s.children[1].data == "list_type"
    assert s.children[1].children[0].data == "list_type"


def test_empty_list_literal():
    s = first_stmt(wrap("let xs: list[int] = [];"))
    assert s.children[2].data == "list_lit"


def test_tool_call_statement():
    s = first_stmt(wrap('send_email("a@corp.example", "s", "b");', "NET_OUT"))
    assert s.data == "call_stmt"
    call = s.children[0]
    assert str(call.children[0]) == "send_email"
    assert len(call.children[1].children) == 3


def test_scoped_and_unscoped_effects():
    plan = parse_source(wrap("", 'READ_FS("docs/"), NET_OUT')).children[0]
    effects = plan.children[1].children
    assert [str(e.children[0]) for e in effects] == ["READ_FS", "NET_OUT"]
    assert str(effects[0].children[1]) == '"docs/"'
    assert effects[1].children[1] is None


def test_empty_permission_budget():
    plan = parse_source(wrap("return 1;")).children[0]
    assert plan.children[1].data == "permits"


def test_else_if_chain():
    src = wrap("if true { return 1; } else if false { return 2; } else { return 3; }")
    s = first_stmt(src)
    assert s.data == "if_stmt"
    else_clause = s.children[2]
    assert else_clause.children[0].data == "if_stmt"


def test_comments_are_ignored():
    src = '# header\nplan "c" # trailing\npermits { } # budget\nreturn 1; # done\n'
    assert parse_source(src).data == "start"


def test_string_escapes():
    s = first_stmt(wrap(r'let s: str = "line\n \"quoted\"";'))
    assert s.children[2].data == "str_lit"


@pytest.mark.parametrize("kw", ["let", "if", "for", "in", "return", "plan", "true", "list", "str"])
def test_keywords_are_reserved(kw):
    with pytest.raises(SaplSyntaxError):
        parse_source(wrap(f"let {kw}: int = 1;"))


def test_identifiers_may_contain_keywords_as_prefix():
    s = first_stmt(wrap("let index: int = 1;"))
    assert str(s.children[0]) == "index"
    s = first_stmt(wrap("let format_str: int = 1;"))
    assert str(s.children[0]) == "format_str"


def test_unterminated_string_is_rejected():
    with pytest.raises(SaplSyntaxError):
        parse_source(wrap('let s: str = "oops;'))


def test_unclosed_block_reports_eof():
    with pytest.raises(SaplSyntaxError) as exc:
        parse_source(wrap("if true { return 1;"))
    assert exc.value.diagnostic.error_code in {"E_UNEXPECTED_EOF", "E_UNEXPECTED_TOKEN"}
