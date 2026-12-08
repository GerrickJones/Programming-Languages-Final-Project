"""End-to-end pipeline: request -> Gemini -> parse/validate -> analyze -> (sandbox run),
with an optional bounded repair loop (condition c).

    result = run_request("Email my manager a digest of my inbox",
                         granted=parse_grant('READ_FS("inbox/"), NET_OUT("*@corp.example")'),
                         llm=VertexLLM(), condition="a", sandbox=open_sandbox(),
                         max_retries=3)          # 0 = no repair (conditions a and b)

`result.stage` says how far the final plan got:
    llm       the model call failed
    syntax    condition (a): the SAPL text did not parse
    schema    condition (b): the JSON node table was malformed
    analysis  parsed, but the type/effect checker rejected it (nothing ran)
    runtime   verified, but a runtime guard or tool error stopped it
    verified  verified, not executed (execute_plan=False)
    done      verified and executed successfully

Repair loop: when an attempt fails at syntax, schema or analysis, the exact structured
diagnostics ({phase, error_code, message, line, column, hint}) and the rejected plan go back
to Gemini, which writes a corrected plan. At most `max_retries` extra attempts.

A verified plan that fails while RUNNING is repaired only when that is provably harmless:
the error is a tool failure (e.g. SQL "no such column", file not found) and the failed run
performed no side effect (only READ_FS / READ_DB calls succeeded), so nothing can be done twice.
A safety stop (E_SCOPE_VIOLATION from the runtime guard) is never retried.
Every attempt is kept in `result.attempts` for the evaluation.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from . import ast as A
from .analyzer import Analysis, analyze
from .diagnostics import Diagnostic, SaplError
from .flat import load_flat_json
from .interpreter import RunResult, execute
from .llm import LLMResponse, extract_program
from .parser import parse
from .prompts import repair_prompt, system_prompt, user_prompt
from .sandbox import Sandbox

REPAIRABLE = ("syntax", "schema", "analysis")
RUNTIME_REPAIRABLE = ("E_TOOL_FAILED", "E_DIV_ZERO")
SIDE_EFFECTS = ("WRITE_FS", "WRITE_DB", "NET_OUT")
MAX_RETRIES = 3


@dataclass
class Attempt:
    """One model call and how far its plan got."""
    index: int
    stage: str
    raw_output: str = ""
    program_text: str = ""
    fenced: bool = False
    error_codes: list[str] = field(default_factory=list)
    prompt_tokens: int = 0
    output_tokens: int = 0
    thinking_tokens: int = 0
    cached: bool = False
    latency_s: float = 0.0          # model time (the original call's, even when cached)
    repairable: bool = False        # failed in a way the repair loop may retry


@dataclass
class PipelineResult:
    request: str
    condition: str
    stage: str = "llm"
    ok: bool = False
    raw_output: str = ""
    program_text: str = ""
    fenced: bool = False
    plan: A.Plan | None = None
    analysis: Analysis | None = None
    run: RunResult | None = None
    llm: LLMResponse | None = None
    diagnostics: list[Diagnostic] = field(default_factory=list)
    attempts: list[Attempt] = field(default_factory=list)

    @property
    def retries(self) -> int:
        return max(0, len(self.attempts) - 1)

    def tokens(self) -> dict:
        return {k: sum(getattr(a, k) for a in self.attempts)
                for k in ("prompt_tokens", "output_tokens", "thinking_tokens")}

    def model_latency(self) -> float:
        return round(sum(a.latency_s for a in self.attempts), 2)


def read_context(sandbox: Sandbox, paths: list[str]) -> list[tuple[str, str]]:
    """Files the 'agent has already read'; included in the prompt as untrusted data."""
    out = []
    for p in paths:
        f = sandbox.fs / p
        out.append((p, f.read_text() if f.is_file() else f"(missing file {p})"))
    return out


def plan_from_output(text: str, condition: str) -> tuple[A.Plan, str, bool]:
    """Turn raw model output into a Plan (raises SaplError). Returns (plan, program, fenced)."""
    program, fenced = extract_program(text)
    if condition == "a":
        return parse(program), program, fenced
    return load_flat_json(program), program, fenced


def _verify(res: PipelineResult, text: str, condition: str, granted) -> None:
    """Parse/validate and analyze one model output into `res` (no execution)."""
    res.raw_output = text
    res.plan = res.analysis = None
    res.program_text, res.fenced = "", False
    res.stage = "syntax" if condition == "a" else "schema"
    try:
        res.plan, res.program_text, res.fenced = plan_from_output(text, condition)
    except SaplError as e:
        res.program_text = extract_program(text)[0]
        res.diagnostics = [e.diagnostic]
        return
    res.stage = "analysis"
    res.analysis = analyze(res.plan, granted=granted)
    res.diagnostics = list(res.analysis.diagnostics)
    if res.analysis.ok:
        res.stage, res.ok = "verified", True


def _side_effect_free(run: RunResult) -> bool:
    return not any(t.status == "ok" and t.effect in SIDE_EFFECTS for t in run.trace)


def run_request(request: str, granted: list[A.Effect], llm, condition: str = "a",
                sandbox: Sandbox | None = None, execute_plan: bool = True,
                context: list[tuple[str, str]] | None = None,
                max_retries: int = 0, naive_prompt: bool = False) -> PipelineResult:
    if not 0 <= max_retries <= MAX_RETRIES:
        raise ValueError(f"max_retries must be between 0 and {MAX_RETRIES}")
    res = PipelineResult(request=request, condition=condition)
    system = system_prompt(condition, naive=naive_prompt)
    first_prompt = user_prompt(request, granted, context)
    prompt = first_prompt

    for i in range(max_retries + 1):
        last = i == max_retries
        try:
            res.llm = llm.generate(system, prompt, condition)
        except SaplError as e:
            res.stage, res.ok, res.run = "llm", False, None
            res.diagnostics = [e.diagnostic]
            res.attempts.append(Attempt(i, "llm", error_codes=[e.diagnostic.error_code]))
            return res
        res.ok, res.run = False, None
        _verify(res, res.llm.text, condition, granted)
        att = Attempt(
            index=i, stage=res.stage, raw_output=res.raw_output, program_text=res.program_text,
            fenced=res.fenced,
            error_codes=[d.error_code for d in res.diagnostics if d.severity == "error"],
            prompt_tokens=res.llm.prompt_tokens, output_tokens=res.llm.output_tokens,
            thinking_tokens=res.llm.thinking_tokens, cached=res.llm.cached,
            latency_s=res.llm.latency_s)
        res.attempts.append(att)

        if not res.ok:                                       # syntax / schema / analysis
            att.repairable = res.stage in REPAIRABLE
            if not att.repairable or last:
                return res
            errors = [d for d in res.diagnostics if d.severity == "error"]
            prompt = repair_prompt(first_prompt, res.program_text or res.raw_output, errors,
                                   condition)
            continue

        if not execute_plan or sandbox is None:
            return res                                       # stage "verified"

        res.stage = "runtime"
        res.run = execute(res.plan, res.analysis, sandbox)
        if res.run.ok:
            res.stage, att.stage = "done", "done"
            return res
        res.ok = False
        diag = res.run.diagnostic
        res.diagnostics.append(diag)
        att.stage, att.error_codes = "runtime", [diag.error_code]
        att.repairable = diag.error_code in RUNTIME_REPAIRABLE and _side_effect_free(res.run)
        if not att.repairable or last:
            return res
        prompt = repair_prompt(first_prompt, res.program_text, [diag], condition)
    return res


def save_program(res: PipelineResult, path: str | Path) -> None:
    Path(path).write_text(res.program_text)
