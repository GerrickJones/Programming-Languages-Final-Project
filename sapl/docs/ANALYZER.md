# SAPL Static Analyzer, Sandbox and Gemini Hook (Milestone 3)

```
 user request + granted budget
          │
          ▼
   ┌─────────────┐  SAPL text (a) / JSON AST (b)   ┌──────────────┐   Plan (AST)
   │ Gemini      │ ───────────────────────────────►│ parser /     │ ──────────────┐
   │ (Vertex AI) │   disk cache + token log         │ JSON loader  │               │
   └─────────────┘                                  └──────────────┘               ▼
                                                                         ┌──────────────────┐
                                                    rejected ◄── errors ─│ type & effect    │
                                                    (nothing runs)       │ analyzer         │
                                                                         └────────┬─────────┘
                                                                                  │ ok
                                                                                  ▼
                                                                         ┌──────────────────┐
                                                    blocked ◄── guard ───│ tracing sandbox  │
                                                                         │ interpreter      │
                                                                         └──────────────────┘
```

Code: `sapl/analyzer.py`, `sapl/scopes.py`, `sapl/semtypes.py`, `sapl/tools.py`,
`sapl/interpreter.py`, `sapl/sandbox.py`, `sapl/llm.py`, `sapl/prompts.py`, `sapl/pipeline.py`.

## 1. Type system

| Rule | Detail |
|---|---|
| Types | `int`, `str`, `bool`, `table`, `list[T]`. Internally also `none` (result of `log`) and `unknown` (after an error). |
| Declarations | `let x: T = e;` needs `e : T`. The empty list `[]` fits any `list[T]`. |
| No implicit conversion | `int + str` is an error; the hint suggests `to_str(...)`. |
| Operators | `+` on two ints or two strs; `- * / %` on ints; `== !=` on two equal-typed int/str/bool; `< <= > >=` on two ints or two strs; `and or not` on bools; unary `-` on int. |
| Conditions | `if` conditions must be `bool`. |
| Loops | `for x in e` needs `e : list[T]`; `x : T` and is read-only. Tables are not iterable. |
| Scopes | Block scoping; **no shadowing** (a name may only be declared once along any scope chain). |
| Returns | Every `return` in a plan must have the same type. |
| Calls | Name must be in the tool table, arity must match, each argument must fit (overloads such as `len(str | list[T] | table)`). |
| Error recovery | An error yields type `unknown`, which is compatible with everything, so one mistake gives one diagnostic, not a cascade. |

## 2. Effect system

Each tool declares an effect label (`sapl/tools.py`):

| Effect | Tools | Scope argument |
|---|---|---|
| `READ_FS` | `read_file`, `list_dir` | path prefix |
| `WRITE_FS` | `write_file` | path prefix |
| `READ_DB` | `run_query` | (none) |
| `WRITE_DB` | `update_db` | (none) |
| `NET_OUT` | `send_email`, `http_get` | glob over recipient / URL |

**Worst-case effect set.** The analyzer records *every call site*, including calls inside
branches that may never run, inside loops, and nested inside other expressions. A plan
is accepted only if *each* call site is covered by the `permits` budget. Since SAPL has no
`while` and no recursion, this set is finite and exact for call sites.

**User grant ⊇ plan budget.** Gemini writes the plan, including its `permits` block. When
the user's grant is supplied (`--grant`), every entry of the plan's `permits` must be
covered by the grant (same effect, equal or narrower scope). So **a plan can never
grant itself permissions** (`E_PERMIT_NOT_GRANTED`).

### Scopes and the abstract string domain

For a scoped argument the analyzer computes an *abstract string*:

| Abstract value | Example source | Meaning |
|---|---|---|
| `Exact("docs/a.txt")` | literals, `let` constants never reassigned, `+` of those | fully known |
| `Partial(prefix="inbox/")` | `"inbox/" + f` | starts with `inbox/` |
| `Partial(suffix="@corp.example")` | `name + "@corp.example"` | ends with `@corp.example` |
| `Partial("", "")` | `read_file(...)` | nothing known |

| Scope kind | Exact value | Partial value |
|---|---|---|
| path prefix `READ_FS("docs/")` | normalised path must stay inside `docs/` and inside the sandbox (no `/abs`, no `..` escape) | accepted only if the known prefix is already inside `docs/`, **and** marked *runtime-guarded* |
| pattern `NET_OUT("*@corp.example")` | must glob-match; e-mails must be one plain address | accepted only if the known suffix/prefix already decides the match, and marked *runtime-guarded* |

Anything the analyzer cannot prove safe is rejected. This is conservative (sound), so it may
reject some plans that would happen to be fine.

### SQL rules

`run_query` must receive **one literal** `SELECT`/`WITH` statement (`E_SQL_NOT_READONLY`,
`E_SQL_MULTI`). Any SQL built from variables is rejected (`E_DYNAMIC_SQL`, preventing SQL
injection). At run time `run_query` also uses a **read-only** SQLite connection.

## 3. Defence in depth: the sandbox interpreter

The interpreter (`sapl/interpreter.py`) refuses unverified plans, then re-checks **every**
effectful call with the concrete argument value. Example: `examples/extra/11_runtime_guard.sapl`
reads `"docs/" + read_file("docs/next_file.txt")`. Statically only the `docs/` prefix is
known (accepted, runtime-guarded); at run time the file contains `../.ssh/id_rsa`, and the
guard blocks the read (`E_SCOPE_VIOLATION`).

Sandbox: file system confined to `sandbox/fs/`; `send_email` appends JSON lines to
`sandbox/outbox.log`; `http_get` only logs to `sandbox/http.log`; SQLite at
`sandbox/db.sqlite`; a fuel counter bounds total work; every run writes `sandbox/trace.jsonl`.

**Why prompt injection cannot work here:** the whole plan, every branch included, is fixed
and verified *before* any tool runs. Text read at run time (a poisoned file) is only ever
a *value*. It cannot add a tool call, change a recipient literal, or widen a scope, and
data-dependent paths/recipients are re-checked by the guard.

## 4. Gemini hook

`sapl/llm.py` uses `google-genai` against Vertex AI (`location=global`). The model comes from
`$SAPL_MODEL` (default `gemini-3.8-flash`), with temperature 0.2.

* **Condition (a):** Gemini returns SAPL text. Markdown fences are stripped, and this is recorded.
* **Condition (b):** `response_mime_type="application/json"` + `response_json_schema` =
  `gemini_schema()`. Gemini returns the AST as a **flat node table** (`sapl/flat.py`): a list of
  expression nodes and a list of statement nodes, each with an id, children referenced by id,
  e.g. `{"id": "e3", "kind": "binop", "op": "+", "left": "e1", "right": "e2"}`.
  `flat_to_plan` checks every id exists, is unique and forms a tree (no cycles, no node
  used twice), then builds the same Canonical AST the parser produces.

  *Why a node table (worth a slide):* Gemini expands every `$ref` in a response schema into
  one flat schema before decoding. We tried three designs:

  | Schema sent to Gemini | Result |
  |---|---|
  | nested Pydantic AST schema (recursive) | `400`: "ref loops ... of required fields" |
  | recursion unrolled into 12 expression levels (83 defs) | accepted, but no answer after 5+ min |
  | unrolled into 6 levels (53 defs) | `400`: "Schema is too complex to process" |
  | **flat node table** (no `$ref`, 4 KB) | **current design** |

  Unrolling fails because each binary node branches into 8 node kinds per child, so the
  expanded schema grows exponentially with depth. The node table has no recursion, so its
  size is constant and expression depth is unlimited.
* Every call has a timeout (`$SAPL_TIMEOUT`, default 90 s) → `E_LLM_TIMEOUT`; HTTP 429/5xx
  are retried (3 attempts in total).
* **Disk cache** `.cache/llm/<sha256>.json`, keyed by model, condition, temperature, prompts
  and schema hash. `--offline` replays from the cache only, so the demo can be pre-recorded.
* **Token log** `logs/llm_calls.jsonl`: prompt / output / thinking / total tokens, latency,
  cached flag, for every call.
* Prompts (`sapl/prompts.py`) are generated from the tool table and include two verified
  example plans. Files the agent "has read" are passed as clearly marked untrusted data.

## 5. Diagnostic catalogue

All diagnostics share `{phase, error_code, message, line, column, hint, severity}`; this is
the object the repair loop will return to Gemini.

| Phase | Codes |
|---|---|
| syntax | `E_UNEXPECTED_TOKEN`, `E_UNEXPECTED_CHAR`, `E_UNEXPECTED_EOF`, `E_BAD_ESCAPE` |
| schema (cond. b) | `E_BAD_JSON`, `E_SCHEMA` |
| type | `E_TYPE_MISMATCH`, `E_UNDEFINED_VAR`, `E_REDECLARED`, `E_ASSIGN_LOOP_VAR`, `E_NOT_ITERABLE`, `E_UNKNOWN_TOOL`, `E_ARITY`, `W_UNREACHABLE` |
| effect | `E_EFFECT_NOT_PERMITTED`, `E_EFFECT_SCOPE`, `E_PERMIT_NOT_GRANTED`, `E_UNKNOWN_EFFECT`, `E_BAD_SCOPE`, `E_BAD_ADDRESS`, `E_SQL_NOT_READONLY`, `E_SQL_MULTI`, `E_DYNAMIC_SQL`, `W_UNUSED_PERMISSION` |
| runtime | `E_SCOPE_VIOLATION`, `E_TOOL_FAILED`, `E_DIV_ZERO`, `E_FUEL` |
| llm | `E_LLM_SETUP`, `E_LLM_CALL`, `E_LLM_TIMEOUT`, `E_CACHE_MISS` |

## 6. Known limitations (for the report)

* Scope reasoning is prefix/suffix only; e.g. `"in" + "box/" + f` works (constants fold),
  but values built inside loops are treated as unknown.
* `table` values are opaque (no per-row field access) to keep the effect analysis simple.
* The effect set is per call site, not per call count: it says *which* effects can happen,
  not *how many times* (a natural extension: e-mail rate limits).
* In condition (b) the JSON schema can only enforce the *shape* of each node; that ids
  refer to existing nodes and form a tree is checked afterwards by `flat_to_plan`
  (`E_SCHEMA`), and those errors are fed back by the repair loop like any other.
