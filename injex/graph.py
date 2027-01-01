"""Render, diff, explain, and lint a container's dependency graph.

Pure data and string operations, zero third-party dependencies — print it,
commit a JSON snapshot, diff two graphs in CI, or enforce module boundaries.
The container builds the ``GraphNode`` list; these functions operate on it."""

from __future__ import annotations

import json
from collections import deque
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class GraphNode:
    label: str
    kind: str  # lifestyle ("singleton"/"transient"/"scoped"), "instance", or "context"
    # (dependency label, is it registered, is it optional/defaulted)
    deps: tuple[tuple[str, bool, bool], ...]
    module: str = ""
    is_async: bool = False
    is_resource: bool = False


@dataclass(frozen=True)
class ForbiddenRule:
    source: str
    target: str
    reason: str | None = None


@dataclass(frozen=True)
class ForbiddenViolation:
    rule: ForbiddenRule
    path: tuple[str, ...]


@dataclass(frozen=True)
class GraphDiff:
    added_nodes: tuple[str, ...]
    removed_nodes: tuple[str, ...]
    changed_kinds: tuple[tuple[str, str, str], ...]
    added_edges: tuple[tuple[str, str], ...]
    removed_edges: tuple[tuple[str, str], ...]

    @property
    def is_empty(self) -> bool:
        return not (
            self.added_nodes
            or self.removed_nodes
            or self.changed_kinds
            or self.added_edges
            or self.removed_edges
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "empty": self.is_empty,
            "added_nodes": list(self.added_nodes),
            "removed_nodes": list(self.removed_nodes),
            "changed_kinds": [
                {"node": node, "before": before, "after": after}
                for node, before, after in self.changed_kinds
            ],
            "added_edges": [{"from": src, "to": dst} for src, dst in self.added_edges],
            "removed_edges": [
                {"from": src, "to": dst} for src, dst in self.removed_edges
            ],
        }

    def to_text(self) -> str:
        if self.is_empty:
            return "No graph changes."
        lines: list[str] = []
        for node in self.added_nodes:
            lines.append(f"+ node: {node}")
        for node in self.removed_nodes:
            lines.append(f"- node: {node}")
        for node, before, after in self.changed_kinds:
            lines.append(f"~ kind: {node} ({before} -> {after})")
        for src, dst in self.added_edges:
            lines.append(f"+ edge: {src} -> {dst}")
        for src, dst in self.removed_edges:
            lines.append(f"- edge: {src} -> {dst}")
        return "\n".join(lines)


def _dep_suffix(registered: bool, optional: bool) -> str:
    if registered:
        return ""
    return " (optional, unregistered)" if optional else " (unregistered)"


def _format_tags(node: GraphNode) -> str:
    tags = [node.kind]
    if node.is_async:
        tags.append("async")
    if node.is_resource:
        tags.append("resource")
    return ", ".join(tags)


def to_text(nodes: list[GraphNode]) -> str:
    lines: list[str] = []
    for node in nodes:
        lines.append(f"{node.label} [{node.kind}]")
        for label, registered, optional in node.deps:
            lines.append(f"    -> {label}{_dep_suffix(registered, optional)}")
    return "\n".join(lines)


def _ids(nodes: list[GraphNode]) -> dict[str, str]:
    ids: dict[str, str] = {}
    for node in nodes:
        ids.setdefault(node.label, f"n{len(ids)}")
        for label, _registered, _optional in node.deps:
            ids.setdefault(label, f"n{len(ids)}")
    return ids


def to_mermaid(nodes: list[GraphNode]) -> str:
    ids = _ids(nodes)
    lines = ["flowchart TD"]
    for label, node_id in ids.items():
        lines.append(f'    {node_id}["{label}"]')
    for node in nodes:
        for label, registered, _optional in node.deps:
            arrow = "-->" if registered else "-.->"
            lines.append(f"    {ids[node.label]} {arrow} {ids[label]}")
    return "\n".join(lines)


def to_dot(nodes: list[GraphNode]) -> str:
    lines = ["digraph injex {", "    rankdir=LR;"]
    seen: set[str] = set()
    for node in nodes:
        for label in (node.label, *(dep[0] for dep in node.deps)):
            if label not in seen:
                seen.add(label)
                lines.append(f'    "{label}";')
    for node in nodes:
        for label, registered, _optional in node.deps:
            style = "" if registered else " [style=dashed]"
            lines.append(f'    "{node.label}" -> "{label}"{style};')
    lines.append("}")
    return "\n".join(lines)


def to_json(nodes: list[GraphNode]) -> str:
    """Emit a deterministic JSON snapshot of the dependency graph."""
    sorted_nodes = sorted(nodes, key=lambda n: (n.label, n.kind, n.module))
    payload = {
        "version": 1,
        "nodes": [
            {
                "label": node.label,
                "kind": node.kind,
                "module": node.module,
                "async": node.is_async,
                "resource": node.is_resource,
                "deps": [
                    {
                        "label": dep_label,
                        "registered": registered,
                        "optional": optional,
                    }
                    for dep_label, registered, optional in sorted(
                        node.deps, key=lambda d: d[0]
                    )
                ],
            }
            for node in sorted_nodes
        ],
    }
    return json.dumps(payload, indent=2)


def from_json(raw: str) -> list[GraphNode]:
    """Parse a JSON graph snapshot produced by ``to_json``."""
    data = json.loads(raw)
    if not isinstance(data, dict) or "nodes" not in data:
        raise ValueError("invalid injex graph JSON: expected object with 'nodes'")
    nodes: list[GraphNode] = []
    for item in data["nodes"]:
        deps = tuple(
            (
                str(dep["label"]),
                bool(dep.get("registered", True)),
                bool(dep.get("optional", False)),
            )
            for dep in item.get("deps", [])
        )
        nodes.append(
            GraphNode(
                label=str(item["label"]),
                kind=str(item["kind"]),
                deps=deps,
                module=str(item.get("module", "")),
                is_async=bool(item.get("async", False)),
                is_resource=bool(item.get("resource", False)),
            )
        )
    return nodes


def diff_graphs(old_nodes: list[GraphNode], new_nodes: list[GraphNode]) -> GraphDiff:
    """Compute structural differences between two dependency graphs."""
    old_kinds: dict[str, set[str]] = {}
    old_edges: set[tuple[str, str]] = set()
    for node in old_nodes:
        old_kinds.setdefault(node.label, set()).add(node.kind)
        for dep_label, _registered, _optional in node.deps:
            old_edges.add((node.label, dep_label))

    new_kinds: dict[str, set[str]] = {}
    new_edges: set[tuple[str, str]] = set()
    for node in new_nodes:
        new_kinds.setdefault(node.label, set()).add(node.kind)
        for dep_label, _registered, _optional in node.deps:
            new_edges.add((node.label, dep_label))

    old_labels = set(old_kinds)
    new_labels = set(new_kinds)

    added_nodes = tuple(sorted(new_labels - old_labels))
    removed_nodes = tuple(sorted(old_labels - new_labels))

    changed_kinds: list[tuple[str, str, str]] = []
    for label in sorted(old_labels & new_labels):
        before = ", ".join(sorted(old_kinds[label]))
        after = ", ".join(sorted(new_kinds[label]))
        if before != after:
            changed_kinds.append((label, before, after))

    added_edges = tuple(sorted(new_edges - old_edges))
    removed_edges = tuple(sorted(old_edges - new_edges))

    return GraphDiff(
        added_nodes=added_nodes,
        removed_nodes=removed_nodes,
        changed_kinds=tuple(changed_kinds),
        added_edges=added_edges,
        removed_edges=removed_edges,
    )


def explain_graph(nodes: list[GraphNode], target_label: str) -> str:
    """Render the resolution tree for ``target_label`` without constructing anything."""
    by_label: dict[str, list[GraphNode]] = {}
    for node in nodes:
        by_label.setdefault(node.label, []).append(node)

    roots = by_label.get(target_label)
    if not roots:
        raise ValueError(
            f"Service '{target_label}' is not registered in the container."
        )

    lines: list[str] = []

    def _visit(
        label: str,
        prefix: str,
        is_last: bool,
        is_root: bool,
        ancestors: set[str],
        registered: bool = True,
        optional: bool = False,
    ) -> None:
        connector = "" if is_root else ("└── " if is_last else "├── ")
        if not registered:
            suffix = _dep_suffix(registered=False, optional=optional)
            lines.append(f"{prefix}{connector}{label}{suffix}")
            return
        if label in ancestors:
            lines.append(f"{prefix}{connector}{label} (cycle)")
            return

        group = by_label.get(label, [])
        if not group:
            lines.append(f"{prefix}{connector}{label} (unregistered)")
            return

        if len(group) == 1:
            node = group[0]
            lines.append(f"{prefix}{connector}{node.label} [{_format_tags(node)}]")
            deps = node.deps
        else:
            kinds = ", ".join(sorted({n.kind for n in group}))
            lines.append(f"{prefix}{connector}{label} [{len(group)} bindings: {kinds}]")
            seen_deps: dict[str, tuple[str, bool, bool]] = {}
            for n in group:
                for dep in n.deps:
                    seen_deps.setdefault(dep[0], dep)
            deps = tuple(seen_deps.values())

        child_prefix = "" if is_root else prefix + ("    " if is_last else "│   ")
        next_ancestors = ancestors | {label}
        for idx, (dep_label, dep_reg, dep_opt) in enumerate(deps):
            _visit(
                dep_label,
                child_prefix,
                is_last=(idx == len(deps) - 1),
                is_root=False,
                ancestors=next_ancestors,
                registered=dep_reg,
                optional=dep_opt,
            )

    _visit(target_label, "", is_last=True, is_root=True, ancestors=set())
    return "\n".join(lines)


def _matches_pattern(node: GraphNode, pattern: str) -> bool:
    """Match a service label or Python module prefix against a rule pattern."""
    clean = pattern[:-2] if pattern.endswith(".*") else pattern
    if node.label == clean:
        return True
    return bool(
        node.module and (node.module == clean or node.module.startswith(f"{clean}."))
    )


def find_forbidden_dependencies(
    nodes: list[GraphNode], rules: list[ForbiddenRule]
) -> list[ForbiddenViolation]:
    """Find transitive dependency paths violating any ``ForbiddenRule``."""
    if not rules:
        return []

    by_label: dict[str, list[GraphNode]] = {}
    for node in nodes:
        by_label.setdefault(node.label, []).append(node)

    violations: list[ForbiddenViolation] = []
    seen_violations: set[tuple[ForbiddenRule, str, str]] = set()

    for rule in rules:
        sources = [n for n in nodes if _matches_pattern(n, rule.source)]
        for src in sources:
            queue: deque[tuple[str, tuple[str, ...]]] = deque(
                [(src.label, (src.label,))]
            )
            visited: set[str] = {src.label}
            while queue:
                current_label, path = queue.popleft()
                for current_node in by_label.get(current_label, []):
                    for dep_label, registered, _optional in current_node.deps:
                        if not registered:
                            continue
                        next_path = (*path, dep_label)
                        dep_nodes = by_label.get(dep_label, [])
                        matched_target = any(
                            _matches_pattern(dn, rule.target) for dn in dep_nodes
                        )
                        if matched_target:
                            key = (rule, src.label, dep_label)
                            if key not in seen_violations:
                                seen_violations.add(key)
                                violations.append(ForbiddenViolation(rule, next_path))
                            continue
                        if dep_label not in visited:
                            visited.add(dep_label)
                            queue.append((dep_label, next_path))
    return violations


def find_unreachable_nodes(nodes: list[GraphNode], roots: list[str]) -> list[GraphNode]:
    """Return registered nodes not reachable from any label in ``roots``."""
    by_label: dict[str, list[GraphNode]] = {}
    for node in nodes:
        by_label.setdefault(node.label, []).append(node)

    reachable: set[str] = set()
    queue: deque[str] = deque()
    for root in roots:
        if root in by_label and root not in reachable:
            reachable.add(root)
            queue.append(root)

    while queue:
        current = queue.popleft()
        for node in by_label.get(current, []):
            for dep_label, registered, _optional in node.deps:
                if registered and dep_label not in reachable:
                    reachable.add(dep_label)
                    queue.append(dep_label)

    return [node for node in nodes if node.label not in reachable]


def to_html(nodes: list[GraphNode]) -> str:
    """Render a self-contained interactive HTML dependency graph viewer.

    Zero external CDN requests: embeds the JSON graph snapshot alongside a
    lightweight SVG DAG layout with search, scope filters, and node inspection.
    """
    from ._graph_html import render_html

    return render_html(to_json(nodes))


_RENDERERS = {
    "text": to_text,
    "mermaid": to_mermaid,
    "dot": to_dot,
    "json": to_json,
    "html": to_html,
}


def render(nodes: list[GraphNode], fmt: str) -> str:
    try:
        renderer = _RENDERERS[fmt]
    except KeyError:
        raise ValueError(
            f"unknown graph format {fmt!r}; "
            "use 'text', 'mermaid', 'dot', 'json', or 'html'"
        ) from None
    return renderer(nodes)
