# SAPL Canonical AST (Milestone 2)

Defined in [`sapl/ast.py`](../sapl/ast.py) as Pydantic v2 models. **Both** ways into the
checker produce exactly this tree:

```
condition (a)  SAPL text ──► Lark LALR(1) parse tree ──► Builder (sapl/parser.py) ──┐
                                                                                    ├──► Plan ──► analyzer (M3)
condition (b)  Gemini JSON ──► Plan.model_validate (sapl/jsonio.py) ────────────────┘
```

## Node reference

Every node has a `kind` tag except `Plan` and `Effect`. All unions are discriminated on
`kind`, so a wrong tag produces an exact error (`at body[0].let.type: Input tag 'float'…`).

| Group | Node (`kind`) | Fields |
|---|---|---|
| Program | `Plan` | `name: str`, `permits: [Effect]`, `body: [Stmt]` |
| | `Effect` | `name: str` (e.g. `READ_FS`), `scope: str \| null` |
| Statements | `let` | `name`, `type: Type`, `value: Expr` |
| | `assign` | `name`, `value` |
| | `if` | `cond`, `then_body: [Stmt]`, `else_body: [Stmt] \| null` (`else if` = one nested `if`) |
| | `for` | `var`, `iterable: Expr`, `body: [Stmt]` |
| | `call_stmt` | `call: Call` |
| | `return` | `value` |
| Expressions | `int_lit` | `value: int ≥ 0` (negative numbers are `unop "-"`) |
| | `str_lit` | `value: str` (escapes already decoded) |
| | `bool_lit` | `value: bool` |
| | `list_lit` | `items: [Expr]` |
| | `var` | `name` |
| | `call` | `func: str`, `args: [Expr]` |
| | `binop` | `op ∈ + - * / % == != < <= > >= and or`, `left`, `right` |
| | `unop` | `op ∈ - not`, `operand` |
| Types | `int` `str` `bool` `table` | — |
| | `list` | `elem: Type` |

## Design decisions

| Decision | Why |
|---|---|
| **One canonical AST for both conditions** | Conditions (a) and (b) then differ *only* in how the plan reaches the analyzer, which makes the experiment fair. |
| **Discriminated unions on `kind`** | Precise validation errors for LLM-produced JSON, and a JSON Schema Gemini can follow. |
| **`extra="forbid"`** | A hallucinated field (`"timeout": 5`) is an error, not silently ignored. |
| **Operators are one `binop` node with an `op` literal** | Smaller schema for the LLM than 13 separate node types. The precedence lives in the grammar/printer, not the tree. |
| **Source spans attached by the parser but excluded from JSON, schema and `==`** | Diagnostics can say "line 12, col 5", while a parsed plan and the same plan loaded from JSON still compare equal. |
| **Canonical form** (`IntLit ≥ 0`, `else if` = nested `If`) | Every plan has exactly one AST, so `parse(format(ast)) == ast` is a testable property. |

## Round-trip guarantee

`sapl/printer.py` prints any AST back to SAPL with **minimal parentheses**. The test
suite checks `parse(format_plan(p)) == p` on all examples **and on 2,000 randomly
generated, deeply nested ASTs**, so the grammar, parser and printer are known to agree.

## Example: `return 1 + 2 * 3;` as JSON

```json
{ "kind": "return",
  "value": { "kind": "binop", "op": "+",
             "left":  { "kind": "int_lit", "value": 1 },
             "right": { "kind": "binop", "op": "*",
                        "left":  { "kind": "int_lit", "value": 2 },
                        "right": { "kind": "int_lit", "value": 3 } } } }
```

## Note for Milestone 3 (Dakari), now resolved

`python -m sapl schema` prints the JSON Schema (uses `$defs`/`$ref`, `anyOf`, `const`,
and a recursive `Expr`). Gemini rejected this recursive schema, so condition (b) now uses a flat node-table
encoding of the same AST (`sapl/flat.py`, see `docs/ANALYZER.md` §4). The nested JSON form
above is still used by `--json` and accepted by `python -m sapl parse FILE.json`.
