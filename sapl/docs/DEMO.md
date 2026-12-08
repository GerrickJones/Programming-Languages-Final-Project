# Dec 1 Demo Plan

Rubric for the Dec 1 demo (30 pts): grammar & AST design (10) · live parser & AST walkthrough
with ≥3 diverse inputs and syntax-error handling (10) · end-to-end vertical slice with 1 valid
request executed and 1 unsafe program rejected with a clear diagnostic (10).

## Before class

```bash
cd ~/sapl && source .venv/bin/activate
python -m pytest -q                           # everything green
python -m sapl sandbox init                   # fresh demo data
# Record the live Gemini part once (needs Vertex AI), so it can be replayed offline:
python -m sapl demo --live --no-pause > /dev/null
python -m sapl demo --live --offline --no-pause | tail -40   # confirm the replay works
```
Make the terminal font large (Ctrl + mouse wheel). The demo is one command: `python -m sapl demo --live`
(press Enter between steps). If the Wi-Fi fails, add `--offline`; the Gemini answers come from the cache.

## Script (≈8 minutes)

| Time | Who | What | Rubric item |
|---|---|---|---|
| 0:00 | Gerrick | Problem: agents call tools one at a time, so a poisoned file can redirect them. Our idea: Gemini must write the whole plan in SAPL first; we verify it before anything runs. | intro |
| 1:00 | Gerrick | Slides: grammar (`docs/GRAMMAR.md`): mandatory `permits`, no `while`, explicit types, LALR(1) = unambiguous. AST: one canonical AST for both text and JSON (`docs/AST.md`). | grammar & AST design |
| 2:30 | Gerrick | **Step 1** parse example 03 → tree. **Step 2** precedence + pretty-printer. **Step 3** syntax error with line/col/hint. **Step 4** the same AST as JSON. | live parser & AST (≥3 inputs) |
| 4:30 | Dakari | **Step 5** accepted plan: worst-case effects table, sandbox trace, e-mail in `outbox.log`. | valid request executed |
| 5:30 | Dakari | **Step 6** prompt injection hidden in a branch → `E_EFFECT_SCOPE`, nothing ran. | unsafe program rejected |
| 6:15 | Dakari | **Step 7** runtime guard (defence in depth). | depth |
| 6:45 | Dakari | **Live Gemini**: request → SAPL → verify → run; second request with the poisoned file as context. | end-to-end |
| 7:30 | both | What's next: repair loop (3 retries), 30–40 prompt benchmark, conditions (a)/(b)/(c). Questions. | |

## Likely questions

* *Why not just tell the LLM not to follow injected instructions?* Prompts are advice; the
  checker is a guarantee. The plan is fixed before data is read, so data cannot add calls.
* *What if Gemini puts the dangerous call in a branch that never runs?* The effect set is
  worst-case: every call site counts (Step 6).
* *What if Gemini just writes `permits { NET_OUT }`?* The plan's budget must be a subset of
  the user's grant (`E_PERMIT_NOT_GRANTED`).
* *What if the path comes from a file?* Statically we need a safe prefix; the concrete value
  is re-checked at run time (Step 7).
* *Is the analysis sound?* Conservative: anything not provably inside the budget is rejected.
  Limitations are listed in `docs/ANALYZER.md` §6.
