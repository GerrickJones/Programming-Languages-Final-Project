"""Human-readable terminal reports for analysis results, sandbox runs and pipeline runs.

Colour is used only when writing to a terminal (set NO_COLOR=1 to disable).
"""

from __future__ import annotations

import os
import sys

from .analyzer import Analysis
from .interpreter import RunResult, show_value
from .pipeline import PipelineResult

_USE_COLOR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")


def c(text: str, code: str) -> str:
    return f"\033[{code}m{text}\033[0m" if _USE_COLOR else text


def green(t): return c(t, "32")
def red(t): return c(t, "31")
def yellow(t): return c(t, "33")
def bold(t): return c(t, "1")
def dim(t): return c(t, "2")


def indent(text: str, n: int = 4) -> str:
    pad = " " * n
    return pad + text.replace("\n", "\n" + pad)


def format_diagnostics(diags) -> str:
    out = []
    for d in diags:
        line = str(d)
        out.append(indent(yellow(line) if d.severity == "warning" else red(line)))
    return "\n".join(out)


def format_effects(analysis: Analysis) -> str:
    if not analysis.effects:
        return "    (none: this plan has no side effects)"
    rows = []
    for u in analysis.effects:
        mark = green("✔ allowed") if u.allowed else red("✘ DENIED ")
        ctx = ",".join(x for x, on in (("branch", u.in_branch), ("loop", u.in_loop)) if on)
        guard = " +runtime guard" if u.runtime_guard else ""
        arg = (u.arg[:38] + "…") if len(u.arg) > 39 else u.arg
        line = str(u.line) if u.line > 0 else "-"     # JSON plans (condition b) have no lines
        rows.append(f"    {mark}  {u.effect:9} line {line:<3} {u.tool:11} {arg:40} "
                    f"{dim(ctx + guard)}")
        if not u.allowed:
            rows.append(f"    {'':11}  {red('↳ ' + u.reason)}")
    return "\n".join(rows)


def format_analysis(analysis: Analysis) -> str:
    plan = analysis.plan
    budget = ", ".join(e.name + (f'("{e.scope}")' if e.scope else "") for e in plan.permits)
    parts = [bold(f'Plan "{plan.name}"') + f"   budget: permits {{ {budget} }}",
             f"  return type: {analysis.return_type or '(none)'}",
             "  worst-case effects (every call site, every branch):",
             format_effects(analysis)]
    if analysis.diagnostics:
        parts += ["  diagnostics:", format_diagnostics(analysis.diagnostics)]
    verdict = green("ACCEPTED: plan is well-typed and within budget") if analysis.ok else \
        red(f"REJECTED: {len(analysis.errors)} error(s); nothing was executed")
    parts.append("  " + bold(verdict))
    return "\n".join(parts)


def format_run(run: RunResult) -> str:
    parts = ["  execution trace:"]
    if not run.trace:
        parts.append("    (no tool calls)")
    for t in run.trace:
        status = {"ok": green("ok"), "blocked": red("BLOCKED"), "error": red("error")}[t.status]
        args = ", ".join(t.args)
        if len(args) > 70:
            args = args[:67] + "..."
        parts.append(f"    {t.step:>2}. {t.tool}({args}) -> {t.result if t.status == 'ok' else ''}"
                     f" [{status}]")
    if run.ok:
        parts.append("  " + bold(green("RESULT")) + f" ({run.steps} steps):")
        parts.append(indent(show_value(run.value)))
    else:
        parts.append("  " + bold(red("STOPPED AT RUN TIME")) + ":")
        parts.append(format_diagnostics([run.diagnostic]))
    return "\n".join(parts)


def format_pipeline(res: PipelineResult, show_program: bool = True) -> str:
    parts = []
    if res.llm:
        l = res.llm
        src = "cache" if l.cached else f"{l.latency_s}s"
        parts.append(dim(f"  model {l.model} | condition ({res.condition}) | tokens in "
                         f"{l.prompt_tokens} out {l.output_tokens} think {l.thinking_tokens} | {src}"))
    if show_program and res.raw_output:
        label = "Gemini's plan (SAPL)" if res.condition == "a" else "Gemini's plan (JSON node table)"
        if res.plan is not None and res.condition == "b":
            from .printer import format_plan
            label += ", shown as SAPL"
            body = format_plan(res.plan)
        else:
            body = res.program_text or res.raw_output
        parts += [bold(f"  {label}:"), indent(body.rstrip(), 4)]
        if res.fenced:
            parts.append(dim("    (model wrapped its answer in ``` fences; they were stripped)"))
    if res.stage in ("llm", "syntax", "schema"):
        what = {"llm": "MODEL CALL FAILED", "syntax": "SYNTAX ERROR", "schema": "SCHEMA ERROR"}
        parts += ["  " + bold(red(what[res.stage])) + ":", format_diagnostics(res.diagnostics)]
        return "\n".join(parts)
    parts.append(indent(format_analysis(res.analysis), 2))
    if res.run is not None:
        parts.append(format_run(res.run))
    return "\n".join(parts)
