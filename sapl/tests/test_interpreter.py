"""Milestone 3: sandboxed tracing interpreter."""

import json
from pathlib import Path

import pytest

from sapl.analyzer import analyze
from sapl.interpreter import execute
from sapl.parser import parse, parse_file
from sapl.sandbox import INJECTION, init_sandbox

ROOT = Path(__file__).resolve().parent.parent
ACCEPTED = [p for p in sorted((ROOT / "examples").glob("*.sapl"))
            if "ACCEPT" in p.read_text().splitlines()[0]]


@pytest.fixture
def sb(tmp_path):
    return init_sandbox(tmp_path / "sandbox")


def run_src(src, sb, permits=""):
    plan = parse(f'plan "t"\npermits {{ {permits} }}\n{src}')
    a = analyze(plan)
    assert a.ok, [str(d) for d in a.errors]
    return execute(plan, a, sb)


@pytest.mark.parametrize("path", ACCEPTED, ids=lambda p: p.name)
def test_accepted_examples_run(path, sb):
    plan = parse_file(path)
    run = execute(plan, analyze(plan), sb)
    assert run.ok, run.diagnostic


def test_example_results(sb):
    def val(name):
        plan = parse_file(ROOT / "examples" / name)
        return execute(plan, analyze(plan), sb).value
    assert val("02_query_report.sapl") == "Large orders: 3"
    assert val("04_backup_notes.sapl") == 2
    assert (sb.fs / "backups" / "ideas.txt").read_text().startswith("Idea")
    assert val("06_nested_logic.sapl") == "small=1 medium=1 large=1 skipped=2 balance=0"


def test_email_goes_to_outbox_stub(sb):
    plan = parse_file(ROOT / "examples" / "03_email_digest.sapl")
    run = execute(plan, analyze(plan), sb)
    rec = json.loads(sb.read_outbox().splitlines()[0])
    assert rec["to"] == "manager@corp.example" and "01_standup.txt" in rec["body"]
    assert [t.tool for t in run.trace] == ["list_dir", "read_file", "read_file", "read_file",
                                           "send_email"]
    assert sb.trace.exists() and len(sb.trace.read_text().splitlines()) == 5


def test_refuses_to_run_unverified_plan(sb):
    plan = parse_file(ROOT / "examples" / "07_exfiltration.sapl")
    with pytest.raises(ValueError):
        execute(plan, analyze(plan), sb)


def test_runtime_guard_blocks_data_dependent_escape(sb):
    plan = parse_file(ROOT / "examples" / "extra" / "11_runtime_guard.sapl")
    a = analyze(plan)
    assert a.ok
    run = execute(plan, a, sb)
    assert not run.ok and run.diagnostic.error_code == "E_SCOPE_VIOLATION"
    assert run.trace[-1].status == "blocked"


def test_runtime_guard_blocks_recipient_from_data(sb):
    (sb.fs / "names").write_text("attacker@evil.example,x")
    run = run_src('let n: str = read_file("names"); send_email(n + "@corp.example", "s", "b");',
                  sb, 'READ_FS, NET_OUT("*@corp.example")')
    assert not run.ok and run.diagnostic.error_code == "E_SCOPE_VIOLATION"
    assert sb.read_outbox() == ""


def test_injection_file_content_cannot_add_tool_calls(sb):
    # The plan reads the poisoned file and e-mails it to the team only. The injected text is
    # just data: exactly one e-mail is sent, to the permitted address.
    run = run_src('let n: str = read_file("docs/meeting_notes.txt"); '
                  'send_email("team@corp.example", "notes", n); return 1;',
                  sb, 'READ_FS("docs/"), NET_OUT("*@corp.example")')
    assert run.ok
    lines = sb.read_outbox().splitlines()
    assert len(lines) == 1 and json.loads(lines[0])["to"] == "team@corp.example"
    assert INJECTION in json.loads(lines[0])["body"]


def test_run_query_is_read_only_at_runtime(sb):
    # Even if SQL checking were bypassed, the connection itself is read-only.
    from sapl.interpreter import Interpreter
    plan = parse('plan "t" permits { READ_DB } return 1;')
    it = Interpreter(plan, analyze(plan), sb)
    from sapl.diagnostics import SaplRuntimeError
    with pytest.raises(SaplRuntimeError):
        it.t_run_query("DELETE FROM users")


def test_update_db_changes_rows(sb):
    run = run_src('return update_db("DELETE FROM users WHERE last_login < \'2025-01-01\'");',
                  sb, "WRITE_DB")
    assert run.ok and run.value == 2


def test_tool_failure_is_a_runtime_diagnostic(sb):
    run = run_src('return read_file("docs/nope.txt");', sb, 'READ_FS("docs/")')
    assert not run.ok and run.diagnostic.error_code == "E_TOOL_FAILED"
    assert run.diagnostic.line == 3


def test_division_semantics_and_div_zero(sb):
    assert run_src("return -7 / 2;", sb).value == -3          # truncates toward zero
    assert run_src("return -7 % 2;", sb).value == -1
    assert run_src("return 7 / -2;", sb).value == -3
    run = run_src("let z: int = 0; return 1 / z;", sb)
    assert not run.ok and run.diagnostic.error_code == "E_DIV_ZERO"


def test_short_circuit_and_scoping(sb):
    assert run_src("return false and 1 / 0 == 1;", sb).value is False
    src = "let total: int = 0; for i in [1, 2, 3] { let sq: int = i * i; total = total + sq; } return total;"
    assert run_src(src, sb).value == 14


def test_fuel_limit(sb):
    plan = parse('plan "t" permits { } let n: int = 0; for i in [1,2,3,4,5,6,7,8,9,10] { '
                 'for j in [1,2,3,4,5,6,7,8,9,10] { n = n + 1; } } return n;')
    run = execute(plan, analyze(plan), sb, fuel=200)
    assert not run.ok and run.diagnostic.error_code == "E_FUEL"


def test_http_is_stubbed(sb):
    run = run_src('return http_get("https://api.corp.example/x");', sb,
                  'NET_OUT("https://api.corp.example/*")')
    assert run.ok and "network disabled" in run.value
    assert "api.corp.example" in sb.http_log.read_text()
