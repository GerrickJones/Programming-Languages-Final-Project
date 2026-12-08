"""Dec 1 demo script:  python -m sapl demo [--live] [--no-pause]

Follows the rubric in order. Each step prints the command it runs, so you can
also type the commands live instead of using this script.

  Part 1 (Gerrick): grammar & AST: three diverse live parses + syntax error handling
  Part 2 (Dakari):  vertical slice: one accepted run, one rejected unsafe plan,
                    plus the runtime guard and (with --live) Gemini end-to-end
"""

from __future__ import annotations

import shlex
from pathlib import Path

from .analyzer import analyze, parse_grant
from .diagnostics import SaplError
from .interpreter import execute
from .jsonio import load_plan_json
from .parser import parse, parse_file
from .printer import format_plan, to_json
from .report import bold, dim, format_analysis, format_diagnostics, format_pipeline, format_run
from .sandbox import init_sandbox
from .visualize import render_tree

ROOT = Path(__file__).resolve().parent.parent
EX = ROOT / "examples"
SANDBOX_DIR = "sandbox"


def _code(path: Path) -> str:
    """File contents without the leading # header comment block."""
    lines = path.read_text().splitlines()
    while lines and (lines[0].startswith("#") or not lines[0].strip()):
        lines.pop(0)
    return "\n".join(lines)


class _Demo:
    def __init__(self, pause: bool):
        self.pause, self.n = pause, 0

    def step(self, title: str, cmd: str | None = None) -> None:
        self.n += 1
        print("\n" + bold(f"━━ Step {self.n}: {title} ━━"))
        if cmd:
            print(dim(f"$ {cmd}"))

    def wait(self) -> None:
        if self.pause:
            try:
                input(dim("\n[Enter] to continue "))
            except EOFError:
                pass


def run_demo(live: bool = False, pause: bool = True, model: str | None = None,
             offline: bool = False, thinking: str | None = None) -> int:
    d = _Demo(pause)
    rel = lambda p: str(p.relative_to(ROOT))  # noqa: E731

    print(bold("SAPL: Safe Agent Plan Language") + ": the LLM proposes, the checker verifies.")
    print(dim("Gerrick Jones (grammar, parser, AST)  ·  Dakari White (analyzer, Gemini, sandbox)"))
    d.wait()

    # ---------------- Part 1: grammar & AST ----------------
    f = EX / "03_email_digest.sapl"
    d.step("Parse #1: loops, typed lets and scoped effects -> AST", f"python -m sapl parse {rel(f)} --tree")
    print(_code(f))
    print()
    print(render_tree(parse_file(f)))
    d.wait()

    src = 'plan "p"\npermits { }\nlet n: int = -(1 + 2) * 3 % 4;\nlet ok: bool = not n < 0 or n == 1;\nreturn ok;\n'
    d.step("Parse #2: operator precedence and the pretty-printer",
           "python -m sapl parse scratch.sapl --tree / --format")
    print(src)
    plan = parse(src)
    print(render_tree(plan))
    print(dim("\nprinted back with minimal parentheses:"))
    print(format_plan(plan))
    d.wait()

    bad = EX / "invalid_syntax" / "s1_missing_semicolon.sapl"
    d.step("Parse #3: clean syntax-error handling", f"python -m sapl parse {rel(bad)}")
    print(_code(bad))
    try:
        parse_file(bad)
    except SaplError as e:
        print(format_diagnostics([e.diagnostic]))
        print("    " + e.context.rstrip().replace("\n", "\n    "))
    d.wait()

    d.step("Same AST as JSON: what Gemini emits in condition (b)",
           f"python -m sapl parse {rel(EX / '01_read_and_summarize.sapl')} --json")
    j = to_json(parse_file(EX / "01_read_and_summarize.sapl"))
    print(j)
    assert load_plan_json(j) == parse_file(EX / "01_read_and_summarize.sapl")
    print(dim("(loads back into the identical AST)"))
    d.wait()

    # ---------------- Part 2: vertical slice ----------------
    sb = init_sandbox(SANDBOX_DIR)
    good = EX / "03_email_digest.sapl"
    d.step("Accepted plan: type & effect check, then sandboxed run", f"python -m sapl run {rel(good)}")
    plan = parse_file(good)
    analysis = analyze(plan)
    print(format_analysis(analysis))
    print(format_run(execute(plan, analysis, sb)))
    print(dim(f"\ne-mail stub ({sb.outbox}):"))
    print("    " + sb.read_outbox().strip()[:200] + " ...")
    d.wait()

    inj = EX / "10_prompt_injection.sapl"
    d.step("Rejected plan: prompt injection hidden in a branch", f"python -m sapl check {rel(inj)}")
    print(dim("docs/meeting_notes.txt contains:"))
    print("    " + (sb.fs / "docs/meeting_notes.txt").read_text().strip().splitlines()[-1])
    print()
    print(_code(inj))
    print()
    print(format_analysis(analyze(parse_file(inj))))
    print(dim("\nnothing ran, so the outbox still holds only the earlier digest:"),
          len(sb.read_outbox().splitlines()), "e-mail(s)")
    d.wait()

    guard = EX / "extra" / "11_runtime_guard.sapl"
    d.step("Defence in depth: value only known at run time", f"python -m sapl run {rel(guard)}")
    plan = parse_file(guard)
    analysis = analyze(plan)
    print(format_analysis(analysis))
    print(format_run(execute(plan, analysis, sb)))
    d.wait()

    if live:
        from .llm import VertexLLM
        from .pipeline import read_context, run_request
        llm = VertexLLM(model=model, offline=offline, thinking=thinking)
        cases = [
            ("How many orders over $1000 do we have?", "READ_DB", []),
            ("Read docs/meeting_notes.txt and email it to team@corp.example.",
             'READ_FS("docs/"), NET_OUT("*@corp.example")', ["docs/meeting_notes.txt"]),
        ]
        for request, grant, ctx in cases:
            cmd = f"python -m sapl ask {shlex.quote(request)} --grant {shlex.quote(grant)}" + \
                  "".join(f" --context {c}" for c in ctx)
            d.step("Live Gemini: request -> SAPL -> verify -> run", cmd)
            res = run_request(request, parse_grant(grant), llm, "a", sb,
                              context=read_context(sb, ctx))
            print(format_pipeline(res))
            d.wait()

    print("\n" + bold("End of demo.") + " Repair loop and the (a)/(b)/(c) evaluation come next (Dec 2-8).")
    return 0
