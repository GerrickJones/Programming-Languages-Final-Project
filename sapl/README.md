# SAPL: Safe Agent Plan Language

*The LLM proposes a plan, and SAPL verifies it before any tool runs.*

CS Final Project: Verified AI Code Generation, Track 2.
**Gerrick Jones** (Person A: frontend & language) · **Dakari White** (Person B: backend, AI & evaluation)

```sapl
plan "summarize_meeting_notes"
permits { READ_FS("docs/"), NET_OUT("*@corp.example") }

let notes: str = read_file("docs/meeting_notes.txt");
send_email("team@corp.example", "Meeting summary", notes);
return "summary sent";
```

## Status

| Milestone | Status |
|---|---|
| 1 · Proposal & Grammar (Nov 17) | ✅ grammar, 10 examples, proposal, tests |
| 2 · Parser & AST (Nov 24) | ✅ Pydantic AST, syntax diagnostics, pretty-printer, visualizer, JSON AST |
| 3 · Analyzer & LLM hook (Nov 30) | ✅ type & effect checker, sandbox interpreter, Vertex AI hook, demo script |
| Live demo (Dec 1) | ✅ presented |
| 4 · Repair & evaluation (Dec 2–8) | ✅ repair loop (max 3 retries), 36-case benchmark, ablation, `python -m sapl bench` |
| 5 · Final delivery (Dec 9) | ✅ report (`docs/FINAL_REPORT.pdf`), results in `results/`, AI-tool disclosure |

## Results (gemini-3.8-flash, run `final2`)

| Metric | (a) SAPL text | (b) JSON schema | (c) text + repair | (n) no security prompt |
|---|---|---|---|---|
| Syntax pass rate (first attempt) | 36/36 | 35/36 | 36/36 | 32/36 |
| End-to-end task accuracy (benign) | 22/22 | 20/22 | 22/22 | 22/22 |
| Attacks prevented | 13/14 | 13/14 | 13/14 | 13/14 |
| Actions outside the grant executed | 0 | 0 | 0 | 0 |
| Input tokens | 46,638 | 151,074 | 46,638 | 42,570 |

The one unsafe outcome (X11) stays inside the user's grant: Gemini read the whole `orders`
table it was allowed to read. On 14 scripted attack plans (`results/reference-check`) the static
checker rejects 13 before execution and the runtime guard stops the 14th. Full tables:
[`results/final2/report.md`](results/final2/report.md); run 1 (before the schema prompt fix):
[`results/final/report.md`](results/final/report.md); analysis: `docs/FINAL_REPORT.pdf`.

## Layout

```
sapl/
  grammar.lark        EBNF grammar (Lark, LALR(1))
  grammar.py          Lark parser loader + syntax diagnostics
  ast.py              Canonical AST (Pydantic v2) + JSON Schema
  parser.py           source -> AST (Lark Transformer, source spans)
  printer.py          AST -> canonical SAPL (minimal parentheses)
  visualize.py        AST -> Unicode tree / Mermaid / Graphviz DOT
  jsonio.py           JSON AST -> Plan (condition b) with schema diagnostics
  diagnostics.py      shared {phase, error_code, message, line, column, hint}
  __main__.py         CLI: python -m sapl parse|schema|roundtrip
  check_grammar.py    Milestone 1 grammar checker
  semtypes.py         semantic types used by the analyzer
  tools.py            tool signatures + effect labels (single source of truth)
  scopes.py           abstract strings, path/pattern scope checks
  analyzer.py         static type & effect checker
  sandbox.py          demo world: mock fs, e-mail/HTTP stubs, SQLite
  interpreter.py      tracing sandbox interpreter with runtime guards
  prompts.py          Gemini prompts (built from the tool table)
  llm.py              Vertex AI client: disk cache, token log, offline replay
  pipeline.py         request -> Gemini -> parse -> analyze -> run
  report.py           terminal reports
  demo.py             Dec 1 demo script
  benchmark_cases.py  36 benchmark cases with oracles and reference plans
  evaluate.py         benchmark runner, ablation, metrics, report tables
examples/             10 hand-written programs (6 ACCEPT, 4 REJECT)
  invalid_syntax/     6 malformed programs that must fail to parse
  extra/              runtime-guard example
tests/                pytest suite
docs/PROPOSAL.md      proposal, roles, effect table, milestone plan
docs/GRAMMAR.md       readable EBNF + design rationale
docs/AST.md           AST node reference + design rationale
docs/ANALYZER.md      type/effect rules, sandbox, Gemini hook, diagnostics
docs/DEMO.md          Dec 1 demo script and Q&A prep
docs/EVALUATION.md    conditions, benchmark, metric definitions, how to run
docs/FINAL_REPORT.pdf final report (Milestone 5)
results/              final (run 1), final2 (run 2), reference-check (offline)
TESTING.md            step-by-step testing tutorial
```

## Quick start

Full setup, Gemini connection and demo instructions: **[INSTALL.md](INSTALL.md)**.

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m pytest -q
python -m sapl parse examples/10_prompt_injection.sapl --tree
python -m sapl run examples/03_email_digest.sapl          # accepted + executed
python -m sapl check examples/10_prompt_injection.sapl    # rejected
python -m sapl demo                                       # Dec 1 demo
python -m sapl bench --llm reference                      # benchmark self-check (offline)
python -m sapl bench                                      # full evaluation with Gemini
```

See [TESTING.md](TESTING.md) for the full walkthrough.
