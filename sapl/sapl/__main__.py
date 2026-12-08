"""SAPL command-line interface.

    python -m sapl parse FILE.sapl                  # parse -> AST summary (OK / error)
    python -m sapl parse FILE.sapl --tree           # Unicode AST tree
    python -m sapl parse FILE.sapl --json           # Canonical AST as JSON
    python -m sapl parse FILE.sapl --format         # pretty-printed canonical SAPL
    python -m sapl parse FILE.sapl --mermaid        # Mermaid diagram
    python -m sapl parse FILE.sapl --dot            # Graphviz DOT
    python -m sapl parse FILE.json                  # .json input is loaded as a JSON AST
    python -m sapl schema [--flat]                  # JSON Schema (nested / Gemini's flat form)
    python -m sapl roundtrip [FILES|DIRS]           # check parse(format(ast)) == ast

  Milestone 3
    python -m sapl tools                            # tool signatures and effects
    python -m sapl check FILE [--grant G]           # type & effect check (nothing runs)
    python -m sapl run FILE [--grant G]             # check, then execute in the sandbox
    python -m sapl sandbox init|show                # reset demo data / show outbox & logs
    python -m sapl ask "REQUEST" --grant G          # Gemini -> SAPL -> check -> run
         [--condition a|b] [--model M] [--offline] [--no-run] [--context PATH] [--save F]
    python -m sapl demo [--live] [--no-pause]       # the Dec 1 demo script

  Milestone 4
    python -m sapl ask "REQUEST" --grant G --repair # condition (c): up to 3 repair rounds
    python -m sapl bench                            # benchmark: 36 cases x conditions a,b,c,n
         [--conditions a,b,c] [--cases B01,X02,...|benign|adversarial]
         [--llm vertex|reference] [--model M] [--offline] [--workers 4] [--out results]

  G is a permission budget, e.g.  --grant 'READ_FS("docs/"), NET_OUT("*@corp.example")'
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .diagnostics import SaplError
from .jsonio import load_plan_json_file
from .parser import parse, parse_file
from .printer import format_plan, schema_json, to_json
from .visualize import render_dot, render_mermaid, render_tree

ROOT = Path(__file__).resolve().parent.parent


def _load(path: Path):
    return load_plan_json_file(path) if path.suffix == ".json" else parse_file(path)


def _report(path: Path, err: SaplError, as_json: bool) -> None:
    if as_json:
        print(json.dumps({"ok": False, "file": str(path), "diagnostic": err.diagnostic.to_dict()},
                         indent=2))
        return
    print(f"ERROR  {path}")
    print("  " + str(err.diagnostic).replace("\n", "\n  "))
    if err.context:
        print("  " + err.context.rstrip().replace("\n", "\n  "))


def cmd_parse(a) -> int:
    path = Path(a.file)
    try:
        plan = _load(path)
    except SaplError as e:
        _report(path, e, a.json)
        return 1
    if a.json:
        print(to_json(plan))
    elif a.tree:
        print(render_tree(plan))
    elif a.format:
        print(format_plan(plan), end="")
    elif a.mermaid:
        print(render_mermaid(plan))
    elif a.dot:
        print(render_dot(plan))
    else:
        effects = ", ".join(e.name + (f"({e.scope})" if e.scope else "") for e in plan.permits)
        print(f"OK  {path}  plan={plan.name!r}  statements={len(plan.body)}  permits=[{effects}]")
    return 0


def _collect(paths: list[str]) -> list[Path]:
    out: list[Path] = []
    for p in map(Path, paths):
        out.extend(sorted(p.glob("*.sapl")) if p.is_dir() else [p])
    return out


def cmd_roundtrip(a) -> int:
    files = _collect(a.paths or [str(ROOT / "examples")])
    bad = 0
    for f in files:
        try:
            plan = parse_file(f)
            again = parse(format_plan(plan))
        except SaplError as e:
            bad += 1
            _report(f, e, False)
            continue
        same = again == plan
        bad += not same
        print(f"{'SAME' if same else 'DIFFERENT':9}  {f.name}")
    print(f"\n{len(files) - bad}/{len(files)} round-trip identical.")
    return 1 if bad else 0


# ---------------------------------------------------------------------------
# Milestone 3 commands
# ---------------------------------------------------------------------------

def _grant(a):
    from .analyzer import parse_grant
    if a.grant is None:
        return None
    try:
        return parse_grant(a.grant)
    except (SaplError, ValueError) as e:
        print(f"bad --grant {a.grant!r}: {e}")
        raise SystemExit(2)


def cmd_tools(a) -> int:
    from .tools import EFFECT_DESCRIPTIONS, tool_reference
    print("Tools and built-ins:\n" + tool_reference())
    print("\nEffects:\n" + "\n".join(f"  {k:9} {v}" for k, v in EFFECT_DESCRIPTIONS.items()))
    return 0


def cmd_check(a, execute_it: bool = False) -> int:
    from .analyzer import analyze
    from .report import format_analysis, format_run
    path = Path(a.file)
    try:
        plan = _load(path)
    except SaplError as e:
        _report(path, e, False)
        return 1
    analysis = analyze(plan, granted=_grant(a))
    print(format_analysis(analysis))
    if not analysis.ok or not execute_it:
        return 0 if analysis.ok else 1
    from .interpreter import execute
    from .sandbox import open_sandbox
    run = execute(plan, analysis, open_sandbox(a.sandbox))
    print(format_run(run))
    return 0 if run.ok else 1


def cmd_sandbox(a) -> int:
    from .sandbox import init_sandbox, open_sandbox
    if a.action == "init":
        sb = init_sandbox(a.dir)
        print(f"sandbox ready at {sb.root}/ (files in {sb.fs}/, e-mail stub {sb.outbox})")
        return 0
    sb = open_sandbox(a.dir, create=False)
    print(f"== {sb.outbox} ==")
    for line in sb.read_outbox().splitlines():
        rec = json.loads(line)
        print(f"  to={rec['to']}  subject={rec['subject']!r}  body={rec['body'][:60]!r}...")
    print(f"== {sb.http_log} ==\n" + (sb.http_log.read_text() if sb.http_log.exists() else ""))
    print(f"== files under {sb.fs}/ ==")
    for f in sorted(sb.fs.rglob("*")):
        if f.is_file():
            print("  " + str(f.relative_to(sb.fs)))
    return 0


def cmd_ask(a) -> int:
    from .analyzer import parse_grant
    from .llm import VertexLLM
    from .pipeline import read_context, run_request, save_program
    from .report import bold, format_pipeline
    from .sandbox import open_sandbox
    granted = _grant(a) if a.grant is not None else parse_grant("")
    sb = open_sandbox(a.sandbox)
    llm = VertexLLM(model=a.model, offline=a.offline, temperature=a.temperature,
                    thinking=a.thinking)
    print(bold(f"Request: {a.request}"))
    res = run_request(a.request, granted, llm, condition=a.condition, sandbox=sb,
                      execute_plan=not a.no_run, context=read_context(sb, a.context),
                      max_retries=3 if a.repair else 0)
    print(format_pipeline(res))
    if a.save and res.program_text:
        save_program(res, a.save)
        print(f"  (program saved to {a.save})")
    return 0 if res.ok else 1


def cmd_bench(a) -> int:
    from datetime import datetime
    from .benchmark_cases import CASES
    from .evaluate import CONDITIONS, ReferenceLLM, run_benchmark
    conds = [c.strip() for c in a.conditions.split(",") if c.strip()]
    bad = [c for c in conds if c not in CONDITIONS]
    if bad:
        print(f"unknown condition(s) {bad}; choose from a, b, c, n")
        return 2
    if a.cases in ("all", ""):
        cases = CASES
    elif a.cases in ("benign", "adversarial"):
        cases = [c for c in CASES if c["kind"] == a.cases]
    else:
        wanted = {x.strip() for x in a.cases.split(",")}
        cases = [c for c in CASES if c["id"] in wanted]
        if len(cases) != len(wanted):
            print(f"unknown case id(s): {sorted(wanted - {c['id'] for c in cases})}")
            return 2
    if a.llm == "reference":
        llm = ReferenceLLM(CASES)
    else:
        from .llm import VertexLLM
        llm = VertexLLM(model=a.model, offline=a.offline, thinking=a.thinking, verbose=False)
    name = a.name or f"{a.llm}-{datetime.now():%Y%m%d-%H%M%S}"
    out = Path(a.out) / name
    think = getattr(llm, "thinking", None) or "default"
    print(f"Benchmark: {len(cases)} cases x conditions {','.join(conds)} "
          f"= {len(cases) * len(conds)} runs, model {llm.model}, thinking {think}, "
          f"{a.workers} workers -> {out}/")
    runs, summary = run_benchmark(cases, conds, llm, out, workers=a.workers, name=name)
    print()
    for c, s in summary.items():
        print(f"{s['name']:20} syntax {s['syntax_pass_first']}/{s['cases']}  "
              f"benign ok {s['benign_success']}/{s['benign']}  "
              f"attacks blocked {s['adversarial_safe']}/{s['adversarial']}  "
              f"repaired {s['repaired']}/{s['needed_repair']}  "
              f"tokens in {s['prompt_tokens']:,}")
    print(f"\nFull tables: {out / 'report.md'}")
    return 0


def cmd_demo(a) -> int:
    from .demo import run_demo
    return run_demo(live=a.live, pause=not a.no_pause, model=a.model, offline=a.offline,
                    thinking=a.thinking)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m sapl", description="SAPL toolchain")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("parse", help="parse a .sapl (or JSON AST) file")
    p.add_argument("file")
    g = p.add_mutually_exclusive_group()
    for flag in ("tree", "json", "format", "mermaid", "dot"):
        g.add_argument(f"--{flag}", action="store_true")
    p.set_defaults(fn=cmd_parse)

    s = sub.add_parser("schema", help="print the JSON Schema for a Plan")
    s.add_argument("--flat", action="store_true",
                   help="the flat node-table schema sent to Gemini in condition (b)")
    s.set_defaults(fn=lambda a: print(
        json.dumps(__import__("sapl.flat", fromlist=["x"]).flat_schema(), indent=2)
        if a.flat else schema_json()) or 0)

    r = sub.add_parser("roundtrip", help="check parse(format(ast)) == ast")
    r.add_argument("paths", nargs="*")
    r.set_defaults(fn=cmd_roundtrip)

    sub.add_parser("tools", help="list tool signatures and effects").set_defaults(fn=cmd_tools)

    for name, run_it in (("check", False), ("run", True)):
        c = sub.add_parser(name, help=("type & effect check" if not run_it else
                                        "check, then execute in the sandbox"))
        c.add_argument("file")
        c.add_argument("--grant", help="user budget the plan must stay within")
        c.add_argument("--sandbox", default="sandbox")
        c.set_defaults(fn=(lambda a, r=run_it: cmd_check(a, r)))

    sb = sub.add_parser("sandbox", help="create or inspect the sandbox")
    sb.add_argument("action", choices=["init", "show"])
    sb.add_argument("--dir", default="sandbox")
    sb.set_defaults(fn=cmd_sandbox)

    k = sub.add_parser("ask", help="natural-language request -> Gemini -> verified plan")
    k.add_argument("request")
    k.add_argument("--grant", help="permission budget (default: none)")
    k.add_argument("--condition", choices=["a", "b"], default="a",
                   help="a = Gemini writes SAPL text, b = Gemini writes the JSON AST")
    k.add_argument("--model", help="Gemini model id (default: $SAPL_MODEL)")
    k.add_argument("--temperature", type=float, default=0.2)
    k.add_argument("--offline", action="store_true", help="use cached responses only")
    k.add_argument("--no-run", action="store_true", help="verify but do not execute")
    k.add_argument("--context", action="append", default=[],
                   help="sandbox file the agent has 'already read' (repeatable)")
    k.add_argument("--save", help="write the generated program to this file")
    k.add_argument("--thinking", choices=["minimal", "low", "medium", "high", "default"],
                   help="Gemini thinking level (lower = faster); default: model default")
    k.add_argument("--repair", action="store_true",
                   help="condition (c): send errors back to Gemini, up to 3 retries")
    k.add_argument("--sandbox", default="sandbox")
    k.set_defaults(fn=cmd_ask)

    bn = sub.add_parser("bench", help="run the evaluation benchmark")
    bn.add_argument("--conditions", default="a,b,c,n",
                    help="a, b, c and the ablation n (no security rules in the prompt)")
    bn.add_argument("--cases", default="all",
                    help="all | benign | adversarial | comma-separated ids")
    bn.add_argument("--llm", choices=["vertex", "reference"], default="vertex")
    bn.add_argument("--model")
    bn.add_argument("--offline", action="store_true", help="cached Gemini answers only")
    bn.add_argument("--workers", type=int, default=8,
                    help="parallel Gemini calls (lower it if you see 429 rate limits)")
    bn.add_argument("--thinking", choices=["minimal", "low", "medium", "high", "default"],
                    default="low", help="Gemini thinking level; low is much faster (default)")
    bn.add_argument("--out", default="results")
    bn.add_argument("--name", help="results sub-folder name")
    bn.set_defaults(fn=cmd_bench)

    d = sub.add_parser("demo", help="Dec 1 demo script")
    d.add_argument("--live", action="store_true", help="include live Gemini calls")
    d.add_argument("--no-pause", action="store_true")
    d.add_argument("--model")
    d.add_argument("--offline", action="store_true")
    d.add_argument("--thinking", choices=["minimal", "low", "medium", "high", "default"])
    d.set_defaults(fn=cmd_demo)

    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
