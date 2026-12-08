"""Milestone 2 tests: Lark -> Canonical AST, syntax diagnostics, pretty-printer,
JSON AST loading, visualizers, and the parse/print round-trip property."""

import json
import random
from pathlib import Path

import pytest

from sapl import ast as A
from sapl.__main__ import main as cli
from sapl.diagnostics import SaplSchemaError, SaplSyntaxError
from sapl.jsonio import load_plan_json
from sapl.parser import parse, parse_file
from sapl.printer import format_expr, format_plan, to_json
from sapl.visualize import render_dot, render_mermaid, render_tree

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = sorted((ROOT / "examples").glob("*.sapl"))
INVALID = sorted((ROOT / "examples" / "invalid_syntax").glob("*.sapl"))


def wrap(body: str, permits: str = "") -> str:
    return f'plan "t"\npermits {{ {permits} }}\n{body}'


def expr(src: str):
    return parse(wrap(f"return {src};")).body[0].value


# --- AST shape --------------------------------------------------------------------

def test_plan_header_and_permits():
    p = parse(wrap("", 'READ_FS("docs/"), NET_OUT'))
    assert p.name == "t"
    assert p.permits == [A.Effect(name="READ_FS", scope="docs/"), A.Effect(name="NET_OUT")]
    assert p.body == []


def test_let_with_list_type():
    s = parse(wrap('let xs: list[list[str]] = [["a"]];')).body[0]
    assert isinstance(s, A.Let)
    assert s.type == A.ListType(elem=A.ListType(elem=A.StrType()))
    assert s.value == A.ListLit(items=[A.ListLit(items=[A.StrLit(value="a")])])


def test_precedence_in_ast():
    assert expr("1 + 2 * 3") == A.BinOp(op="+", left=A.IntLit(value=1),
                                        right=A.BinOp(op="*", left=A.IntLit(value=2),
                                                      right=A.IntLit(value=3)))
    e = expr("not a and b or c")
    assert e.op == "or" and e.left.op == "and" and e.left.left.op == "not"


def test_negative_number_is_unary_minus():
    assert expr("-5") == A.UnaryOp(op="-", operand=A.IntLit(value=5))


def test_else_if_is_nested_if_in_else_body():
    s = parse(wrap("if a { return 1; } else if b { return 2; } else { return 3; }")).body[0]
    assert isinstance(s.else_body[0], A.If)
    assert s.else_body[0].else_body == [A.Return(value=A.IntLit(value=3))]


def test_if_without_else_has_none():
    s = parse(wrap("if a { log(\"x\"); }")).body[0]
    assert s.else_body is None
    assert s.then_body[0] == A.CallStmt(call=A.Call(func="log", args=[A.StrLit(value="x")]))


def test_for_loop():
    s = parse(wrap('for f in list_dir("d/") { x = x + 1; }')).body[0]
    assert s.var == "f" and isinstance(s.iterable, A.Call) and isinstance(s.body[0], A.Assign)


def test_empty_call_and_empty_list():
    assert expr("now()") == A.Call(func="now", args=[])
    assert expr("[]") == A.ListLit(items=[])


def test_string_escapes_are_decoded():
    assert expr(r'"a\n\t\"q\"\\"').value == 'a\n\t"q"\\'


def test_bad_escape_is_syntax_error_with_position():
    with pytest.raises(SaplSyntaxError) as e:
        parse(wrap(r'return "bad \q";'))
    d = e.value.diagnostic
    assert d.error_code == "E_BAD_ESCAPE" and d.line == 3 and d.column == 13


def test_spans_are_recorded():
    p = parse_file(ROOT / "examples" / "01_read_and_summarize.sapl")
    let = p.body[0]
    assert let.span.line == 8 and let.span.column == 1
    assert let.value.span.line == 8


def test_spans_do_not_affect_equality_or_json():
    a = parse("plan \"x\" permits { } return 1;")
    b = parse("plan \"x\"\n\n\npermits { }\n\n   return 1;")
    assert a.body[0].span != b.body[0].span
    assert a == b
    assert "span" not in to_json(a)


@pytest.mark.parametrize("path", EXAMPLES, ids=lambda p: p.name)
def test_every_example_builds_an_ast(path):
    plan = parse_file(path)
    assert isinstance(plan, A.Plan) and plan.permits and plan.body


@pytest.mark.parametrize("path", INVALID, ids=lambda p: p.name)
def test_invalid_examples_still_fail_through_ast_parser(path):
    with pytest.raises(SaplSyntaxError):
        parse_file(path)


# --- pretty-printer & round trip -----------------------------------------------------

@pytest.mark.parametrize("path", EXAMPLES, ids=lambda p: p.name)
def test_example_round_trip(path):
    plan = parse_file(path)
    assert parse(format_plan(plan)) == plan


@pytest.mark.parametrize("path", EXAMPLES, ids=lambda p: p.name)
def test_printer_is_idempotent(path):
    once = format_plan(parse_file(path))
    assert format_plan(parse(once)) == once


@pytest.mark.parametrize("src,printed", [
    ("(1 + 2) * 3", "(1 + 2) * 3"),
    ("1 + (2 * 3)", "1 + 2 * 3"),
    ("10 - (3 - 2)", "10 - (3 - 2)"),
    ("(10 - 3) - 2", "10 - 3 - 2"),
    ("(a < b) == c", "(a < b) == c"),
    ("not (a and b)", "not (a and b)"),
    ("-(x + 1)", "-(x + 1)"),
    ("- -x", "-(-x)"),
    ("(a or b) and c", "(a or b) and c"),
])
def test_minimal_parentheses(src, printed):
    assert format_expr(expr(src)) == printed


# Random AST generator for the property test --------------------------------------
_NAMES = ["a", "b", "count", "x_1", "index", "format_str"]
_STRS = ["", "hi", 'quote"d', "back\\slash", "new\nline", "tab\t", "#not a comment", "ünïcode"]
_BINOPS = list(A.BinOp.model_fields["op"].annotation.__args__)


def rand_expr(r: random.Random, depth: int):
    if depth <= 0 or r.random() < 0.3:
        return r.choice([
            lambda: A.IntLit(value=r.randint(0, 999)),
            lambda: A.StrLit(value=r.choice(_STRS)),
            lambda: A.BoolLit(value=r.random() < 0.5),
            lambda: A.Var(name=r.choice(_NAMES)),
        ])()
    k = r.randint(0, 3)
    if k == 0:
        return A.BinOp(op=r.choice(_BINOPS), left=rand_expr(r, depth - 1), right=rand_expr(r, depth - 1))
    if k == 1:
        return A.UnaryOp(op=r.choice(["-", "not"]), operand=rand_expr(r, depth - 1))
    if k == 2:
        return A.Call(func=r.choice(["len", "f", "read_file"]),
                      args=[rand_expr(r, depth - 1) for _ in range(r.randint(0, 3))])
    return A.ListLit(items=[rand_expr(r, depth - 1) for _ in range(r.randint(0, 3))])


def rand_type(r: random.Random, depth: int = 2):
    if depth and r.random() < 0.3:
        return A.ListType(elem=rand_type(r, depth - 1))
    return r.choice([A.IntType(), A.StrType(), A.BoolType(), A.TableType()])


def rand_stmts(r: random.Random, depth: int, n: int):
    out = []
    for _ in range(n):
        k = r.randint(0, 5 if depth > 0 else 3)
        if k == 0:
            out.append(A.Let(name=r.choice(_NAMES), type=rand_type(r), value=rand_expr(r, 3)))
        elif k == 1:
            out.append(A.Assign(name=r.choice(_NAMES), value=rand_expr(r, 3)))
        elif k == 2:
            out.append(A.CallStmt(call=A.Call(func="log", args=[rand_expr(r, 2)])))
        elif k == 3:
            out.append(A.Return(value=rand_expr(r, 3)))
        elif k == 4:
            els = r.choice([None, rand_stmts(r, depth - 1, r.randint(0, 2)),
                            [A.If(cond=rand_expr(r, 2), then_body=rand_stmts(r, depth - 1, 1))]])
            out.append(A.If(cond=rand_expr(r, 3), then_body=rand_stmts(r, depth - 1, r.randint(0, 2)),
                            else_body=els))
        else:
            out.append(A.For(var=r.choice(_NAMES), iterable=rand_expr(r, 2),
                             body=rand_stmts(r, depth - 1, r.randint(0, 2))))
    return out


def test_round_trip_property_on_random_asts():
    """parse(format(ast)) == ast for 2000 random, deeply nested plans."""
    r = random.Random(20261201)
    for i in range(2000):
        plan = A.Plan(name=r.choice(_STRS),
                      permits=[A.Effect(name=r.choice(["READ_FS", "NET_OUT"]),
                                        scope=r.choice([None, "docs/", "*@corp.example"]))
                               for _ in range(r.randint(0, 2))],
                      body=rand_stmts(r, 2, r.randint(0, 4)))
        src = format_plan(plan)
        assert parse(src) == plan, f"iteration {i}:\n{src}"


# --- JSON AST (condition b) ------------------------------------------------------------

@pytest.mark.parametrize("path", EXAMPLES, ids=lambda p: p.name)
def test_json_round_trip(path):
    plan = parse_file(path)
    assert load_plan_json(to_json(plan)) == plan


def test_json_schema_shape():
    schema = A.plan_json_schema()
    assert set(schema["required"]) == {"name", "permits", "body"}
    assert "kind" in schema["$defs"]["Let"]["required"]
    assert "span" not in json.dumps(schema)


@pytest.mark.parametrize("bad,needle", [
    ('{"name": "x", "permits": [], "body": [{"kind": "while"}]}', "body[0]"),
    ('{"name": "x", "permits": [], "body": [{"kind": "let", "name": "a", '
     '"type": {"kind": "float"}, "value": {"kind": "int_lit", "value": 1}}]}', "float"),
    ('{"name": "x", "permits": [], "body": [], "extra": 1}', "extra"),
    ('{"permits": [], "body": []}', "name"),
    ('{"name": "x", "permits": [], "body": [{"kind": "return", '
     '"value": {"kind": "int_lit", "value": -3}}]}', "greater than or equal"),
])
def test_bad_json_ast_gives_schema_diagnostic(bad, needle):
    with pytest.raises(SaplSchemaError) as e:
        load_plan_json(bad)
    d = e.value.diagnostic
    assert d.phase == "schema" and d.error_code == "E_SCHEMA"
    assert needle in d.message


def test_non_json_gives_bad_json_diagnostic():
    with pytest.raises(SaplSchemaError) as e:
        load_plan_json("```json\n{}\n```")
    assert e.value.diagnostic.error_code == "E_BAD_JSON"


# --- visualizers & CLI -----------------------------------------------------------------

def test_tree_render():
    out = render_tree(parse_file(ROOT / "examples" / "10_prompt_injection.sapl"))
    assert out.startswith('Plan "summarize_meeting_notes"')
    assert 'Str "attacker@evil.example"' in out
    assert "└── " in out


def test_mermaid_and_dot_render():
    plan = parse_file(ROOT / "examples" / "03_email_digest.sapl")
    m, d = render_mermaid(plan), render_dot(plan)
    assert m.startswith("flowchart TD") and "-->" in m
    assert d.startswith("digraph SAPL {") and d.rstrip().endswith("}") and "->" in d


def test_cli_parse_and_roundtrip(capsys, tmp_path):
    f = ROOT / "examples" / "02_query_report.sapl"
    assert cli(["parse", str(f)]) == 0
    assert "OK" in capsys.readouterr().out
    assert cli(["parse", str(f), "--json"]) == 0
    j = tmp_path / "p.json"
    j.write_text(capsys.readouterr().out)
    assert cli(["parse", str(j), "--format"]) == 0
    assert 'plan "count_big_orders"' in capsys.readouterr().out
    assert cli(["roundtrip"]) == 0


def test_cli_reports_errors_as_json(capsys):
    bad = ROOT / "examples" / "invalid_syntax" / "s1_missing_semicolon.sapl"
    assert cli(["parse", str(bad), "--json"]) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False and out["diagnostic"]["phase"] == "syntax"
