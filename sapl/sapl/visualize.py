"""AST visualizer: Unicode tree (terminal), Mermaid and Graphviz DOT.

All three renderers share one walk, `_children`, which turns any AST node into
(label, [(edge_label, child), ...]).
"""

from __future__ import annotations

from . import ast as A
from .printer import format_effect, format_type, quote


def _label(n) -> str:
    if isinstance(n, A.Plan):
        return f"Plan {quote(n.name)}"
    if isinstance(n, A.Effect):
        return f"Effect {format_effect(n)}"
    if isinstance(n, A.Let):
        return f"Let {n.name}: {format_type(n.type)}"
    if isinstance(n, A.Assign):
        return f"Assign {n.name}"
    if isinstance(n, A.If):
        return "If"
    if isinstance(n, A.For):
        return f"For {n.var}"
    if isinstance(n, A.CallStmt):
        return "CallStmt"
    if isinstance(n, A.Return):
        return "Return"
    if isinstance(n, A.Call):
        return f"Call {n.func}()"
    if isinstance(n, A.BinOp):
        return f"BinOp {n.op}"
    if isinstance(n, A.UnaryOp):
        return f"UnaryOp {n.op}"
    if isinstance(n, A.Var):
        return f"Var {n.name}"
    if isinstance(n, A.IntLit):
        return f"Int {n.value}"
    if isinstance(n, A.StrLit):
        v = n.value if len(n.value) <= 40 else n.value[:37] + "..."
        return f"Str {quote(v)}"
    if isinstance(n, A.BoolLit):
        return f"Bool {'true' if n.value else 'false'}"
    if isinstance(n, A.ListLit):
        return "List"
    return type(n).__name__


class _Group:
    """A synthetic node for a list of statements (permits/body/then/else)."""

    def __init__(self, name: str, items: list):
        self.name, self.items = name, items


def _children(n) -> list[tuple[str, object]]:
    if isinstance(n, _Group):
        return [("", c) for c in n.items]
    if isinstance(n, A.Plan):
        return [("", _Group("permits", n.permits)), ("", _Group("body", n.body))]
    if isinstance(n, (A.Let, A.Assign, A.Return)):
        return [("value", n.value)]
    if isinstance(n, A.CallStmt):
        return [("", n.call)]
    if isinstance(n, A.If):
        kids = [("cond", n.cond), ("", _Group("then", n.then_body))]
        if n.else_body is not None:
            kids.append(("", _Group("else", n.else_body)))
        return kids
    if isinstance(n, A.For):
        return [("in", n.iterable), ("", _Group("body", n.body))]
    if isinstance(n, A.Call):
        return [(f"arg{i}", a) for i, a in enumerate(n.args)]
    if isinstance(n, A.BinOp):
        return [("left", n.left), ("right", n.right)]
    if isinstance(n, A.UnaryOp):
        return [("", n.operand)]
    if isinstance(n, A.ListLit):
        return [(f"[{i}]", x) for i, x in enumerate(n.items)]
    return []


def _text(n) -> str:
    return n.name if isinstance(n, _Group) else _label(n)


def render_tree(plan: A.Plan) -> str:
    """Unicode box-drawing tree, e.g. for `python -m sapl parse FILE --tree`."""
    lines = [_text(plan)]

    def walk(node, prefix: str):
        kids = _children(node)
        for i, (edge, child) in enumerate(kids):
            last = i == len(kids) - 1
            branch = "└── " if last else "├── "
            tag = f"{edge}: " if edge else ""
            lines.append(f"{prefix}{branch}{tag}{_text(child)}")
            walk(child, prefix + ("    " if last else "│   "))

    walk(plan, "")
    return "\n".join(lines)


def _graph(plan: A.Plan):
    nodes: list[tuple[str, str, bool]] = []   # (id, label, is_group)
    edges: list[tuple[str, str, str]] = []

    def walk(node) -> str:
        nid = f"n{len(nodes)}"
        nodes.append((nid, _text(node), isinstance(node, _Group)))
        for edge, child in _children(node):
            edges.append((nid, walk(child), edge))
        return nid

    walk(plan)
    return nodes, edges


def render_mermaid(plan: A.Plan) -> str:
    """Mermaid flowchart; paste into https://mermaid.live or a Markdown file."""
    nodes, edges = _graph(plan)
    esc = lambda s: s.replace('"', "#quot;")  # noqa: E731
    out = ["flowchart TD"]
    for nid, label, group in nodes:
        out.append(f'    {nid}(["{esc(label)}"])' if group else f'    {nid}["{esc(label)}"]')
    for a, b, lbl in edges:
        out.append(f"    {a} -->|{esc(lbl)}| {b}" if lbl else f"    {a} --> {b}")
    return "\n".join(out)


def render_dot(plan: A.Plan) -> str:
    """Graphviz DOT; render with `dot -Tpng ast.dot -o ast.png`."""
    nodes, edges = _graph(plan)
    esc = lambda s: s.replace("\\", "\\\\").replace('"', '\\"')  # noqa: E731
    out = ["digraph SAPL {", '    node [shape=box, fontname="Helvetica"];']
    for nid, label, group in nodes:
        style = ', style="rounded,dashed"' if group else ""
        out.append(f'    {nid} [label="{esc(label)}"{style}];')
    for a, b, lbl in edges:
        out.append(f'    {a} -> {b} [label="{esc(lbl)}"];' if lbl else f"    {a} -> {b};")
    out.append("}")
    return "\n".join(out)
