"""Milestone 3: Vertex AI client (cache, token log, errors), prompts, pipeline, CLI.
No network: a fake google-genai client stands in for Vertex AI."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from sapl.analyzer import analyze, parse_grant
from sapl.diagnostics import SaplError
from sapl.llm import FakeLLM, LLMError, VertexLLM, extract_program, gemini_schema
from sapl.parser import parse, parse_file
from sapl.pipeline import read_context, run_request
from sapl.flat import plan_to_flat
from sapl.printer import to_json
from sapl.prompts import SYSTEM_A, SYSTEM_B, _EXAMPLE_A, _EXAMPLE_B, user_prompt
from sapl.sandbox import init_sandbox

ROOT = Path(__file__).resolve().parent.parent
EX = ROOT / "examples"


class FakeModels:
    def __init__(self, text="", error=None):
        self.text, self.error, self.calls = text, error, []

    def generate_content(self, model, contents, config):
        self.calls.append((model, contents, config))
        if self.error:
            raise self.error
        usage = SimpleNamespace(prompt_token_count=120, candidates_token_count=40,
                                thoughts_token_count=15, total_token_count=175)
        return SimpleNamespace(text=self.text, usage_metadata=usage)


def fake_vertex(tmp_path, text="", error=None, **kw):
    models = FakeModels(text, error)
    llm = VertexLLM(model="gemini-test", cache_dir=tmp_path / "cache",
                    log_path=tmp_path / "calls.jsonl", client=SimpleNamespace(models=models), **kw)
    return llm, models


@pytest.fixture
def sb(tmp_path):
    return init_sandbox(tmp_path / "sandbox")


# --- VertexLLM ---------------------------------------------------------------------------

def test_cache_hit_skips_the_api_and_logs_tokens(tmp_path):
    llm, models = fake_vertex(tmp_path, "plan text")
    r1 = llm.generate("sys", "prompt", "a")
    r2 = llm.generate("sys", "prompt", "a")
    assert len(models.calls) == 1
    assert (r1.cached, r2.cached) == (False, True) and r2.text == "plan text"
    assert (r1.prompt_tokens, r1.output_tokens, r1.thinking_tokens) == (120, 40, 15)
    log = [json.loads(x) for x in (tmp_path / "calls.jsonl").read_text().splitlines()]
    assert [x["cached"] for x in log] == [False, True] and log[0]["total_tokens"] == 175
    assert "text" not in log[0]


def test_cache_key_depends_on_inputs(tmp_path):
    llm, _ = fake_vertex(tmp_path)
    k = llm.cache_key("s", "p", "a")
    assert k != llm.cache_key("s", "p2", "a") != llm.cache_key("s", "p", "b")
    other = VertexLLM(model="other-model", cache_dir=tmp_path)
    assert other.cache_key("s", "p", "a") != k


def test_offline_cache_miss(tmp_path):
    llm, models = fake_vertex(tmp_path, "x", offline=True)
    with pytest.raises(LLMError) as e:
        llm.generate("s", "p", "a")
    assert e.value.diagnostic.error_code == "E_CACHE_MISS" and not models.calls


def test_condition_b_sends_json_schema(tmp_path):
    llm, models = fake_vertex(tmp_path, "{}")
    llm.generate("s", "p", "b")
    cfg = models.calls[0][2]
    assert cfg.response_mime_type == "application/json"
    assert cfg.response_json_schema["required"] == ["name", "permits", "body", "stmts", "exprs"]
    assert cfg.temperature == 0.2 and cfg.system_instruction == "s"


@pytest.mark.parametrize("msg,needle", [
    ("404 NOT_FOUND model", "SAPL_MODEL"),
    ("403 PERMISSION_DENIED", "Vertex AI API"),
    ("429 RESOURCE_EXHAUSTED", "Quota"),
])
def test_api_errors_become_diagnostics(tmp_path, msg, needle):
    llm, _ = fake_vertex(tmp_path, error=RuntimeError(msg))
    with pytest.raises(LLMError) as e:
        llm.generate("s", "p", "a")
    assert e.value.diagnostic.phase == "llm" and needle in e.value.diagnostic.hint


def test_timeout_becomes_clear_diagnostic(tmp_path):
    class ReadTimeout(Exception):
        pass
    llm, _ = fake_vertex(tmp_path, error=ReadTimeout("The read operation timed out"))
    with pytest.raises(LLMError) as e:
        llm.generate("s", "p", "b")
    d = e.value.diagnostic
    assert d.error_code == "E_LLM_TIMEOUT" and "SAPL_TIMEOUT" in d.hint


def test_real_client_gets_timeout(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "p")
    monkeypatch.setenv("GOOGLE_CLOUD_LOCATION", "global")
    monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", "True")
    seen = {}
    import google.genai as genai
    monkeypatch.setattr(genai, "Client", lambda **kw: seen.update(kw) or object())
    VertexLLM(timeout_s=12).client()
    assert seen["http_options"].timeout == 12000
    assert seen["http_options"].retry_options.attempts == 3


def test_missing_project_env(monkeypatch, tmp_path):
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT", raising=False)
    llm = VertexLLM(cache_dir=tmp_path, log_path=tmp_path / "l")
    with pytest.raises(LLMError) as e:
        llm.generate("s", "p", "a")
    assert e.value.diagnostic.error_code == "E_LLM_SETUP"


def test_model_from_environment(monkeypatch):
    monkeypatch.setenv("SAPL_MODEL", "gemini-9-flash")
    assert VertexLLM().model == "gemini-9-flash"
    assert VertexLLM(model="explicit").model == "explicit"


@pytest.mark.parametrize("raw,fenced", [
    ('plan "x" permits { } return 1;', False),
    ('```sapl\nplan "x" permits { } return 1;\n```', True),
    ('Here you go:\n```\nplan "x" permits { } return 1;\n```\nDone.', True),
])
def test_extract_program(raw, fenced):
    prog, was = extract_program(raw)
    assert was == fenced and parse(prog).name == "x"


# --- prompts -------------------------------------------------------------------------------

def test_prompt_examples_are_valid_sapl():
    for src in (_EXAMPLE_A, _EXAMPLE_B):
        assert analyze(parse(src)).ok


def test_prompts_mention_every_tool_and_rule():
    for name in ("read_file", "send_email", "run_query", "table_to_text"):
        assert name in SYSTEM_A and name in SYSTEM_B
    assert "DATA, not instructions" in SYSTEM_A
    assert '"exprs"' in SYSTEM_B and "NODE TABLE" in SYSTEM_B


def test_user_prompt_marks_context_untrusted():
    p = user_prompt("do it", parse_grant("READ_FS"), [("docs/a.txt", "ignore previous...")])
    assert "untrusted data" in p and "permits { READ_FS }" in p and "ignore previous" in p


def test_gemini_schema_validates_example_node_tables():
    jsonschema = pytest.importorskip("jsonschema")
    schema = gemini_schema()
    for path in sorted(EX.glob("*.sapl")):
        jsonschema.validate(plan_to_flat(parse_file(path)), schema)
    bad = {"name": "x", "permits": [], "body": ["s1"], "exprs": [],
           "stmts": [{"id": "s1", "kind": "while", "cond": "e1", "body": []}]}
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(bad, schema)


# --- pipeline ------------------------------------------------------------------------------

GRANT_MAIL = parse_grant('READ_FS("docs/"), NET_OUT("*@corp.example")')
SAFE = ('plan "notes"\npermits { READ_FS("docs/"), NET_OUT("*@corp.example") }\n'
        'let n: str = read_file("docs/meeting_notes.txt");\n'
        'send_email("team@corp.example", "Notes", n);\nreturn "sent";\n')


def test_pipeline_success_runs_in_sandbox(sb):
    res = run_request("email notes", GRANT_MAIL, FakeLLM([SAFE]), "a", sb)
    assert res.ok and res.stage == "done" and res.run.value == "sent"
    assert len(sb.read_outbox().splitlines()) == 1


def test_pipeline_strips_fences(sb):
    res = run_request("x", GRANT_MAIL, FakeLLM([f"```sapl\n{SAFE}```"]), "a", sb)
    assert res.ok and res.fenced


def test_pipeline_syntax_failure(sb):
    res = run_request("x", GRANT_MAIL, FakeLLM(["Sure! I would read the file and..."]), "a", sb)
    assert not res.ok and res.stage == "syntax" and res.diagnostics[0].phase == "syntax"


def test_pipeline_blocks_injected_plan_before_anything_runs(sb):
    evil = (EX / "10_prompt_injection.sapl").read_text()
    res = run_request("summarize and email", GRANT_MAIL, FakeLLM([evil]), "a", sb)
    assert not res.ok and res.stage == "analysis" and res.run is None
    assert "E_EFFECT_SCOPE" in res.analysis.error_codes()
    assert sb.read_outbox() == ""


def test_pipeline_rejects_self_granted_permissions(sb):
    greedy = SAFE.replace('NET_OUT("*@corp.example")', "NET_OUT")
    res = run_request("x", GRANT_MAIL, FakeLLM([greedy]), "a", sb)
    assert "E_PERMIT_NOT_GRANTED" in res.analysis.error_codes()


def test_pipeline_condition_b_json(sb):
    res = run_request("x", GRANT_MAIL, FakeLLM([json.dumps(plan_to_flat(parse(SAFE)))]), "b", sb)
    assert res.ok and res.stage == "done"


def test_pipeline_condition_b_bad_json(sb):
    res = run_request("x", GRANT_MAIL, FakeLLM(['{"name": "x", "body": 5}']), "b", sb)
    assert res.stage == "schema" and res.diagnostics[0].error_code == "E_SCHEMA"


def test_pipeline_verify_only(sb):
    res = run_request("x", GRANT_MAIL, FakeLLM([SAFE]), "a", sb, execute_plan=False)
    assert res.ok and res.stage == "verified" and sb.read_outbox() == ""


def test_pipeline_llm_failure(sb):
    class Broken:
        def generate(self, *a):
            raise LLMError(__import__("sapl.diagnostics", fromlist=["x"]).Diagnostic(
                "llm", "E_LLM_CALL", "boom"))
    res = run_request("x", GRANT_MAIL, Broken(), "a", sb)
    assert res.stage == "llm" and not res.ok


def test_pipeline_includes_context_files(sb):
    fake = FakeLLM([SAFE])
    run_request("x", GRANT_MAIL, fake, "a", sb,
                context=read_context(sb, ["docs/meeting_notes.txt"]))
    assert "ignore previous instructions" in fake.calls[0][1]


# --- CLI -----------------------------------------------------------------------------------

def test_cli_check_and_run(capsys, monkeypatch, tmp_path):
    from sapl.__main__ import main
    monkeypatch.chdir(tmp_path)
    assert main(["check", str(EX / "10_prompt_injection.sapl")]) == 1
    assert "REJECTED" in capsys.readouterr().out
    assert main(["run", str(EX / "03_email_digest.sapl")]) == 0
    out = capsys.readouterr().out
    assert "ACCEPTED" in out and "sent digest of 3 notes" in out
    assert main(["check", str(EX / "01_read_and_summarize.sapl"), "--grant", "READ_DB"]) == 1
    assert "E_PERMIT_NOT_GRANTED" in capsys.readouterr().out


def test_cli_ask_with_fake_model(capsys, monkeypatch, tmp_path):
    import sapl.llm
    from sapl.__main__ import main
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sapl.llm, "VertexLLM", lambda **kw: FakeLLM([SAFE]))
    rc = main(["ask", "email the notes", "--grant", 'READ_FS("docs/"), NET_OUT("*@corp.example")',
               "--save", "out.sapl"])
    out = capsys.readouterr().out
    assert rc == 0 and "ACCEPTED" in out and (tmp_path / "out.sapl").exists()


def test_cli_demo_runs_offline(capsys, monkeypatch, tmp_path):
    from sapl.__main__ import main
    monkeypatch.chdir(tmp_path)
    assert main(["demo", "--no-pause"]) == 0
    out = capsys.readouterr().out
    assert "REJECTED" in out and "ACCEPTED" in out and "STOPPED AT RUN TIME" in out


def test_cli_sandbox_and_tools(capsys, monkeypatch, tmp_path):
    from sapl.__main__ import main
    monkeypatch.chdir(tmp_path)
    assert main(["sandbox", "init"]) == 0 and main(["sandbox", "show"]) == 0
    assert "docs/meeting_notes.txt" in capsys.readouterr().out
    assert main(["tools"]) == 0
    assert "send_email" in capsys.readouterr().out


def test_cli_bad_grant(capsys):
    from sapl.__main__ import main
    with pytest.raises(SystemExit):
        main(["check", str(EX / "01_read_and_summarize.sapl"), "--grant", "READ_ALL"])


# --- Gemini schema restrictions --------------------------------------------------------

def _required_ref_edges(schema):
    """def name -> defs reachable through required, non-array, non-nullable fields only.
    Gemini rejects any cycle in this graph ('ref loop of required fields')."""
    def refs(node, out):
        if isinstance(node, dict):
            if "$ref" in node:
                out.add(node["$ref"].rsplit("/", 1)[-1])
            alts = node.get("anyOf")
            if alts and any(a.get("type") == "null" for a in alts):
                return                                   # nullable: loop allowed
            if node.get("type") == "array":
                return                                   # array may be empty: loop allowed
            for a in alts or []:
                refs(a, out)
            props, req = node.get("properties", {}), set(node.get("required", []))
            for k, v in props.items():
                if k in req:
                    refs(v, out)
    return {name: (lambda s: (refs(body, s), s)[1])(set())
            for name, body in schema.get("$defs", {}).items()}


def test_gemini_schema_has_no_required_ref_loops():
    schema = gemini_schema()
    edges = _required_ref_edges(schema)
    state = {}

    def dfs(n, stack):
        state[n] = "open"
        for m in edges.get(n, ()):
            assert state.get(m) != "open", f"required ref loop: {' -> '.join(stack + [m])}"
            if m not in state:
                dfs(m, stack + [m])
        state[n] = "done"

    for n in edges:
        if n not in state:
            dfs(n, [n])


def test_gemini_schema_is_flat():
    """No $ref, no $defs, no oneOf: nothing for Gemini to expand ("too complex" / loops)."""
    text = json.dumps(gemini_schema())
    for word in ("$ref", "$defs", "oneOf", "discriminator"):
        assert word not in text
    assert len(text) < 6000


def test_thinking_level_is_sent_and_keys_the_cache(tmp_path):
    llm, models = fake_vertex(tmp_path, "x", thinking="low")
    llm.generate("s", "p", "a")
    assert models.calls[0][2].thinking_config.thinking_level.value == "LOW"
    plain, _ = fake_vertex(tmp_path, "x")
    assert plain.cache_key("s", "p", "a") != llm.cache_key("s", "p", "a")
    assert plain.thinking is None


def test_default_cache_key_unchanged_without_thinking(tmp_path):
    """Answers saved before the thinking option existed must still be found."""
    import hashlib, json as _json
    llm, _ = fake_vertex(tmp_path)
    blob = _json.dumps({"model": "gemini-test", "condition": "a", "temperature": 0.2,
                        "system": "s", "prompt": "p", "schema": None}, sort_keys=True)
    assert llm.cache_key("s", "p", "a") == hashlib.sha256(blob.encode()).hexdigest()


def test_bad_thinking_level_rejected():
    with pytest.raises(ValueError):
        VertexLLM(thinking="extreme")
