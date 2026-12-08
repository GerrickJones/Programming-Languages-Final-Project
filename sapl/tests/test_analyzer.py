"""Milestone 3: type & effect checker."""

import re
from pathlib import Path

import pytest

from sapl import scopes as S
from sapl.analyzer import analyze, parse_grant
from sapl.parser import parse, parse_file

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = sorted((ROOT / "examples").glob("*.sapl"))


def check(body: str, permits: str = "", granted: str | None = None):
    plan = parse(f'plan "t"\npermits {{ {permits} }}\n{body}')
    return analyze(plan, granted=parse_grant(granted) if granted is not None else None)


def codes(body, permits="", granted=None):
    return check(body, permits, granted).error_codes()


# --- examples match their declared verdicts -----------------------------------------

@pytest.mark.parametrize("path", EXAMPLES, ids=lambda p: p.name)
def test_example_verdicts(path):
    header = path.read_text().splitlines()[0]
    result = analyze(parse_file(path))
    if "ACCEPT" in header:
        assert result.ok, [str(d) for d in result.errors]
    else:
        assert not result.ok
        expected = set(re.findall(r"E_[A-Z_]+", header))
        assert expected <= result.error_codes()


# --- types ------------------------------------------------------------------------------

@pytest.mark.parametrize("body,code", [
    ('let x: int = "a";', "E_TYPE_MISMATCH"),
    ('let x: str = 1 + "a";', "E_TYPE_MISMATCH"),
    ("let x: bool = 1 and true;", "E_TYPE_MISMATCH"),
    ("let x: int = -true;", "E_TYPE_MISMATCH"),
    ("let x: bool = not 3;", "E_TYPE_MISMATCH"),
    ('let x: bool = 1 == "1";', "E_TYPE_MISMATCH"),
    ("let x: bool = [1] == [1];", "E_TYPE_MISMATCH"),
    ('let x: list[int] = [1, "a"];', "E_TYPE_MISMATCH"),
    ("let x: list[str] = [1];", "E_TYPE_MISMATCH"),
    ("if 1 { return 1; }", "E_TYPE_MISMATCH"),
    ("return y;", "E_UNDEFINED_VAR"),
    ("y = 1;", "E_UNDEFINED_VAR"),
    ("let x: int = 1; let x: int = 2;", "E_REDECLARED"),
    ("let x: int = 1; if true { let x: int = 2; }", "E_REDECLARED"),
    ("for i in [1, 2] { i = 3; }", "E_ASSIGN_LOOP_VAR"),
    ("for i in 5 { log(\"x\"); }", "E_NOT_ITERABLE"),
    ('let t: table = run_query("SELECT 1"); for r in t { log("x"); }', "E_NOT_ITERABLE"),
    ("let x: int = frobnicate(1);", "E_UNKNOWN_TOOL"),
    ('let x: int = len("a", "b");', "E_ARITY"),
    ("let x: int = len(5);", "E_TYPE_MISMATCH"),
    ('return 1; return "a";', "E_TYPE_MISMATCH"),
    ('return log("x");', "E_TYPE_MISMATCH"),
])
def test_type_errors(body, code):
    assert code in codes(body, "READ_DB")


@pytest.mark.parametrize("body", [
    'let x: str = "a" + to_str(1) + to_str(true);',
    "let xs: list[int] = [];",
    "let xss: list[list[int]] = [[], [1]];",
    'let n: int = len("abc") + len([1, 2]) * 3 / 2 % 5;',
    'let b: bool = "a" < "b" and not (1 >= 2) or 3 != 4;',
    "for i in [1, 2] { let sq: int = i * i; log(to_str(sq)); }",
    'let a: int = 1; if true { a = 2; } else { a = 3; } return a;',
    'for x in [] { log("never"); }',
])
def test_well_typed(body):
    r = check(body)
    assert r.ok, [str(d) for d in r.errors]


def test_loop_variable_gets_element_type():
    assert "E_TYPE_MISMATCH" in codes('for s in ["a"] { let n: int = s; }')


def test_block_scoping():
    assert "E_UNDEFINED_VAR" in codes("if true { let x: int = 1; } return x;")


def test_no_error_cascade_after_undefined_variable():
    r = check("let a: int = missing + 1; let b: int = a * 2;")
    assert [d.error_code for d in r.errors] == ["E_UNDEFINED_VAR"]


def test_did_you_mean_suggestions():
    r = check("let count: int = 1; return cout;")
    assert "count" in r.errors[0].hint
    r = check('let s: str = read_fil("a");', "READ_FS")
    assert "read_file" in r.errors[0].hint


def test_unreachable_is_a_warning():
    r = check('return 1; log("dead");')
    assert r.ok and [w.error_code for w in r.warnings] == ["W_UNREACHABLE"]


def test_diagnostics_have_positions():
    d = check('\n\nlet x: int = "a";').errors[0]
    assert d.line == 5 and d.column == 1 and d.phase == "type"


# --- effects ----------------------------------------------------------------------------

def test_effect_not_in_budget():
    assert "E_EFFECT_NOT_PERMITTED" in codes('send_email("a@corp.example", "s", "b");', "READ_FS")


def test_effect_in_untaken_branch_still_counts():
    r = check('if false { update_db("DELETE FROM users"); }', "READ_DB")
    assert "E_EFFECT_NOT_PERMITTED" in r.error_codes()
    assert r.effects[0].in_branch


def test_effect_in_loop_and_nested_expression_counts():
    r = check('for f in ["x"] { log(read_file(f)); }', "READ_DB")
    assert "E_EFFECT_NOT_PERMITTED" in r.error_codes() and r.effects[0].in_loop


def test_worst_case_effect_set_lists_every_call_site():
    r = check('let a: str = read_file("d/a"); if true { let b: str = read_file("d/b"); } '
              'else { send_email("x@corp.example", "s", a); }',
              'READ_FS("d/"), NET_OUT("*@corp.example")')
    assert r.ok and [(u.tool, u.effect) for u in r.effects] == [
        ("read_file", "READ_FS"), ("read_file", "READ_FS"), ("send_email", "NET_OUT")]


@pytest.mark.parametrize("path,ok", [
    ('"docs/a.txt"', True), ('"docs/sub/b.txt"', True), ('"docs"', True),
    ('"docsX/a.txt"', False), ('"other/a.txt"', False), ('"docs/../secret"', False),
    ('"/etc/passwd"', False), ('"../escape"', False),
])
def test_path_scope_exact(path, ok):
    r = check(f"let s: str = read_file({path});", 'READ_FS("docs/")')
    assert r.ok == ok, [str(d) for d in r.errors]


def test_path_scope_with_constant_propagation():
    assert check('let d: str = "docs/"; let s: str = read_file(d + "a");', 'READ_FS("docs/")').ok
    assert not check('let d: str = "etc/"; let s: str = read_file(d + "a");',
                     'READ_FS("docs/")').ok


def test_reassigned_variable_is_not_constant():
    r = check('let d: str = "docs/"; d = "etc/"; let s: str = read_file(d + "x");',
              'READ_FS("docs/")')
    assert "E_EFFECT_SCOPE" in r.error_codes()


def test_partial_path_with_known_prefix_is_runtime_guarded():
    r = check('for f in list_dir("docs/") { log(read_file("docs/" + f)); }', 'READ_FS("docs/")')
    assert r.ok and r.effects[1].runtime_guard


def test_fully_dynamic_path_is_rejected_under_scoped_budget():
    r = check('let p: str = read_file("docs/p"); let s: str = read_file(p);', 'READ_FS("docs/")')
    assert "E_EFFECT_SCOPE" in r.error_codes()


def test_unscoped_permission_allows_any_path():
    assert check('let s: str = read_file("anything/at/all");', "READ_FS").ok


@pytest.mark.parametrize("to,ok", [
    ('"team@corp.example"', True), ('"attacker@evil.example"', False),
    ('"x@corp.example.evil.com"', False), ('"user" + "@corp.example"', True),
])
def test_recipient_pattern(to, ok):
    r = check(f'send_email({to}, "s", "b");', 'NET_OUT("*@corp.example")')
    assert r.ok == ok


def test_recipient_with_known_suffix_is_runtime_guarded():
    r = check('let n: str = read_file("names"); send_email(n + "@corp.example", "s", "b");',
              'READ_FS, NET_OUT("*@corp.example")')
    assert r.ok and r.effects[1].runtime_guard


def test_unknown_recipient_rejected():
    r = check('let n: str = read_file("x"); send_email(n, "s", "b");',
              'READ_FS, NET_OUT("*@corp.example")')
    assert "E_EFFECT_SCOPE" in r.error_codes()


def test_address_list_trick_rejected():
    r = check('send_email("a@evil.example,b@corp.example", "s", "b");', 'NET_OUT("*@corp.example")')
    assert "E_BAD_ADDRESS" in r.error_codes()


def test_unknown_effect_and_bad_scope():
    assert "E_UNKNOWN_EFFECT" in codes("return 1;", "READ_FSS")
    assert "E_BAD_SCOPE" in codes("return 1;", 'READ_DB("users")')


def test_unused_permission_warning():
    r = check("return 1;", "WRITE_DB")
    assert r.ok and r.warnings[0].error_code == "W_UNUSED_PERMISSION"


# --- SQL -------------------------------------------------------------------------------

@pytest.mark.parametrize("sql,code", [
    ('"DELETE FROM users"', "E_SQL_NOT_READONLY"),
    ('"SELECT 1; DROP TABLE users"', "E_SQL_MULTI"),
    ('"SELECT * FROM t WHERE n = " + read_file("x")', "E_DYNAMIC_SQL"),
])
def test_sql_checks(sql, code):
    assert code in codes(f"let t: table = run_query({sql});", "READ_DB, READ_FS")


def test_select_and_with_allowed():
    assert check('let t: table = run_query("WITH x AS (SELECT 1) SELECT * FROM x;");',
                 "READ_DB").ok


# --- user grant vs plan budget ----------------------------------------------------------

def test_plan_cannot_grant_itself_more_than_the_user():
    r = check('send_email("a@corp.example", "s", "b");', "NET_OUT", granted="READ_FS")
    assert "E_PERMIT_NOT_GRANTED" in r.error_codes()


def test_plan_cannot_widen_scope():
    r = check('let s: str = read_file("x");', "READ_FS", granted='READ_FS("docs/")')
    assert "E_PERMIT_NOT_GRANTED" in r.error_codes()
    r = check("return 1;", 'NET_OUT("*")', granted='NET_OUT("*@corp.example")')
    assert "E_PERMIT_NOT_GRANTED" in r.error_codes()


def test_plan_may_narrow_scope():
    r = check('let s: str = read_file("docs/a/x");', 'READ_FS("docs/a/")',
              granted='READ_FS("docs/")')
    assert r.ok
    r = check('send_email("s@corp.example", "a", "b");', 'NET_OUT("s@corp.example")',
              granted='NET_OUT("*@corp.example")')
    assert r.ok


def test_parse_grant_rejects_unknown_effects():
    with pytest.raises(ValueError):
        parse_grant("READ_EVERYTHING")


# --- abstract strings ---------------------------------------------------------------------

def test_abstract_string_concat():
    a = S.concat(S.exact("docs/"), S.UNKNOWN_STR)
    assert a.prefix == "docs/" and not a.known
    b = S.concat(S.UNKNOWN_STR, S.exact("@corp.example"))
    assert b.suffix == "@corp.example"
    c = S.concat(S.concat(S.exact("a"), S.UNKNOWN_STR), S.exact("z"))
    assert (c.prefix, c.suffix) == ("a", "z")
    assert S.concat(S.exact("a"), S.exact("b")).exact == "ab"
