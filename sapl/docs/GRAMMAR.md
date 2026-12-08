# SAPL Grammar v0.1 (EBNF) and Design Rationale

The executable grammar is [`sapl/grammar.lark`](../sapl/grammar.lark). This page has the same
grammar in conventional EBNF, followed by the design decisions to present on Dec 1.

## EBNF

```ebnf
(* ---------- program ---------- *)
program      = "plan" , STRING , permits , { statement } ;
permits      = "permits" , "{" , [ effect , { "," , effect } ] , "}" ;
effect       = EFFECT_NAME , [ "(" , STRING , ")" ] ;

(* ---------- statements ---------- *)
statement    = let_stmt | assign_stmt | if_stmt | for_stmt | call_stmt | return_stmt ;
let_stmt     = "let" , NAME , ":" , type , "=" , expr , ";" ;
assign_stmt  = NAME , "=" , expr , ";" ;
call_stmt    = call , ";" ;
return_stmt  = "return" , expr , ";" ;
if_stmt      = "if" , expr , block , [ "else" , ( block | if_stmt ) ] ;
for_stmt     = "for" , NAME , "in" , expr , block ;
block        = "{" , { statement } , "}" ;

(* ---------- types ---------- *)
type         = "int" | "str" | "bool" | "table" | "list" , "[" , type , "]" ;

(* ---------- expressions (lowest -> highest precedence) ---------- *)
expr         = or_expr ;
or_expr      = and_expr , { "or" , and_expr } ;                 (* left-assoc *)
and_expr     = not_expr , { "and" , not_expr } ;                (* left-assoc *)
not_expr     = "not" , not_expr | comparison ;
comparison   = sum , [ ( "==" | "!=" | "<" | "<=" | ">" | ">=" ) , sum ] ;   (* non-assoc *)
sum          = product , { ( "+" | "-" ) , product } ;          (* left-assoc *)
product      = unary , { ( "*" | "/" | "%" ) , unary } ;        (* left-assoc *)
unary        = "-" , unary | atom ;
atom         = INT | STRING | "true" | "false" | NAME | call
             | "[" , [ args ] , "]" | "(" , expr , ")" ;
call         = NAME , "(" , [ args ] , ")" ;
args         = expr , { "," , expr } ;

(* ---------- lexical ---------- *)
EFFECT_NAME  = upper , { upper | digit | "_" } ;
NAME         = ( lower | "_" ) , { letter | digit | "_" } ;    (* minus keywords *)
INT          = digit , { digit } ;
STRING       = '"' , { escape | char - ( '"' | "\" | newline ) } , '"' ;
COMMENT      = "#" , { char - newline } ;                      (* ignored *)
```

**Reserved keywords:** `plan permits let if else for in return and or not true false int str bool table list`

## Design decisions and trade-offs

| Decision | Why | Trade-off |
|---|---|---|
| **The permission budget is part of the syntax** (`permits {…}` is mandatory) | Every plan carries its own security contract, so the checker never has to guess. A plan without a budget is not even a program. | A little boilerplate in every plan. |
| **Only `for x in collection`, no `while`** | Every plan terminates, so the worst-case effect set is finite and computable statically. | No open-ended polling or retry loops (agents should not need them inside one plan). |
| **Explicit type on every `let`** | The type checker gives precise diagnostics ("declared int, got str"), and those make better repair hints for Gemini. | More tokens for the LLM to produce. |
| **Calls are the only expression statements** | `x + 1;` on its own line does nothing, so we forbid it and keep the AST simpler. | none |
| **Tools and built-ins share call syntax** | The grammar stays small. The analyzer looks each name up in a signature table, so adding a tool needs no grammar change. | Unknown-tool errors come from the analyzer, not the parser. |
| **Effect names are uppercase and validated semantically** | `permits { READ_FSS }` gets a helpful `E_UNKNOWN_EFFECT` "did you mean READ_FS?" instead of a raw parse error. | none |
| **Scoped effects** `NET_OUT("*@corp.example")` | Least privilege: "you may email, but only inside the company". This is what blocks the prompt-injection example. | Dynamic arguments must be handled conservatively. |
| **Non-associative comparisons** | `a < b < c` means different things in Python and C, so we reject it rather than pick one. | none |
| **Keywords reserved via negative lookahead in `NAME`** | Lark's contextual lexer would otherwise accept `let for: int = 1;`. | A longer regex. |
| **LALR(1) parser** | Lark builds LALR tables at load time and reports any conflict, so a grammar that loads is unambiguous. Parsing is also fast and linear-time. | Grammar must be written in a conflict-free style (as above). |
| **No user-defined functions, no field access on `table`** (v0.1) | Keeps the effect analysis simple for the Dec 1 vertical slice. | Possible stretch goals after the demo. |
