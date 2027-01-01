"""Command line entry point for Injex graph validation and inspection.

Subcommands:
    injex check <module>:<attr> [--format text|json] [--forbid SRC:DST]...
                                [--snapshot FILE] [--root SERVICE]...
                                [--routes MODULE:APP]...
    injex graph <module>:<attr> [--format text|mermaid|dot|json]
    injex explain <module>:<attr> <service> [--name NAME]
    injex diff <old> <new> [--format text|json] [--fail-on-diff]

Standard library only."""

from __future__ import annotations

import argparse
import importlib
import inspect
import json
import os
import pathlib
import sys
from typing import Any

from .container import Container
from .errors import ContainerValidationException, ValidationError, _describe_service
from .graph import ForbiddenRule, GraphNode, diff_graphs, from_json


def _import_attr(spec: str) -> Any:
    if ":" not in spec:
        raise SystemExit(
            f"error: target must be 'module:attribute', got {spec!r} "
            "(e.g. 'myapp.bootstrap:container')"
        )
    module_name, _, attr = spec.partition(":")

    # Make the current directory importable so a project's own module resolves
    # whether invoked as `python -m injex` or via the `injex` console script.
    cwd = os.getcwd()
    if cwd not in sys.path:  # pragma: no cover - depends on how python was invoked
        sys.path.insert(0, cwd)

    try:
        module = importlib.import_module(module_name)
    except Exception as exc:
        raise SystemExit(f"error: could not import '{module_name}': {exc}") from exc

    try:
        return getattr(module, attr)
    except AttributeError:
        raise SystemExit(f"error: '{module_name}' has no attribute '{attr}'") from None


def _load_container(spec: str) -> Container:
    target = _import_attr(spec)

    # Accept a Container directly, or a zero-argument factory that returns one.
    if callable(target) and not isinstance(target, Container):
        try:
            target = target()
        except ContainerValidationException:
            raise
        except Exception as exc:
            raise SystemExit(
                f"error: failed to build container from '{spec}': {exc}"
            ) from exc
    if not isinstance(target, Container):
        raise SystemExit(
            f"error: '{spec}' is not a Container (got {type(target).__name__})"
        )
    return target


def _load_route_target(spec: str) -> Any:
    target = _import_attr(spec)
    # If the attribute is a zero-argument app factory (no parameters at all and
    # not already an app/router/command object), invoke it to obtain the app.
    if callable(target) and not any(
        hasattr(target, attr)
        for attr in (
            "routes",
            "view_functions",
            "commands",
            "registered_commands",
            "callback",
        )
    ):
        try:
            sig = inspect.signature(target)
        except (TypeError, ValueError):
            sig = None
        if sig is not None and not sig.parameters:
            try:
                return target()
            except Exception as exc:
                raise SystemExit(
                    f"error: failed to build routes target from '{spec}': {exc}"
                ) from exc
    return target


def _load_graph_nodes(source: str) -> list[GraphNode]:
    """Load graph nodes from either a JSON snapshot file or a ``module:attr`` spec."""
    path = pathlib.Path(source)
    if path.is_file():
        return from_json(path.read_text(encoding="utf-8"))
    if ":" in source:
        container = _load_container(source)
        return container._build_graph_nodes()
    raise SystemExit(
        f"error: '{source}' is neither an existing file nor a 'module:attribute' target"
    )


def _parse_forbid_rule(raw: str) -> ForbiddenRule:
    if ":" not in raw:
        raise SystemExit(
            f"error: --forbid rule must be 'source:target', got {raw!r} "
            "(e.g. 'myapp.domain:myapp.infra')"
        )
    source, _, target = raw.partition(":")
    source = source.strip()
    target = target.strip()
    if not source or not target:
        raise SystemExit(f"error: --forbid rule cannot be empty: {raw!r}")
    return ForbiddenRule(source=source, target=target)


def _serialize_error(error: ValidationError) -> dict[str, Any]:
    return {
        "code": error.code,
        "service": _describe_service(error.service),
        "name": error.name,
        "path": list(error.path),
        "message": error.message,
        "hint": error.hint,
    }


def _check(
    spec: str,
    output_format: str = "text",
    forbid: list[str] | None = None,
    snapshot: str | None = None,
    roots: list[str] | None = None,
    routes: list[str] | None = None,
) -> int:
    rules = [_parse_forbid_rule(raw) for raw in (forbid or [])]
    route_targets = [_load_route_target(raw) for raw in (routes or [])]
    try:
        container = _load_container(spec)
    except ContainerValidationException as exc:
        errors = list(exc.errors)
    else:
        errors = container.validate(
            roots=roots if roots else None,
            forbidden_rules=rules,
            entrypoints=route_targets,
        )
        if snapshot is not None:
            snapshot_path = pathlib.Path(snapshot)
            if not snapshot_path.is_file():
                raise SystemExit(f"error: snapshot file not found: '{snapshot}'")
            expected_nodes = from_json(snapshot_path.read_text(encoding="utf-8"))
            actual_nodes = container._build_graph_nodes()
            diff = diff_graphs(expected_nodes, actual_nodes)
            if not diff.is_empty:
                errors.append(
                    ValidationError(
                        service=spec,
                        name=None,
                        message=(
                            f"Dependency graph drifted from snapshot '{snapshot}':\n"
                            f"{diff.to_text()}"
                        ),
                        code="snapshot_drift",
                    )
                )

    if output_format == "json":
        payload = {
            "target": spec,
            "ok": not errors,
            "errors": [_serialize_error(error) for error in errors],
        }
        print(json.dumps(payload))
        return 0 if not errors else 1

    if not errors:
        print(f"OK: {spec} — dependency graph is valid")
        return 0
    print(f"FAIL: {spec} — {len(errors)} error(s):", file=sys.stderr)
    for error in errors:
        print(f"  - {error}", file=sys.stderr)
        if error.hint:
            print(f"    Hint: {error.hint}", file=sys.stderr)
    return 1


def _graph(spec: str, output_format: str = "text") -> int:
    container = _load_container(spec)
    print(container.graph(output_format))
    return 0


def _explain(spec: str, service: str, name: str | None = None) -> int:
    container = _load_container(spec)
    try:
        print(container.explain(service, name=name))
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


def _diff(
    old_source: str,
    new_source: str,
    output_format: str = "text",
    fail_on_diff: bool = False,
) -> int:
    old_nodes = _load_graph_nodes(old_source)
    new_nodes = _load_graph_nodes(new_source)
    diff = diff_graphs(old_nodes, new_nodes)
    if output_format == "json":
        print(json.dumps(diff.to_dict(), indent=2))
    else:
        print(diff.to_text())
    return 1 if (fail_on_diff and not diff.is_empty) else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="injex",
        description=(
            "Validate, inspect, and diff an Injex container's dependency graph."
        ),
    )
    subcommands = parser.add_subparsers(dest="command", required=True)

    check = subcommands.add_parser(
        "check",
        help="Validate a container without constructing services (for CI).",
    )
    check.add_argument(
        "target",
        help="Container to validate, as 'module:attribute' "
        "(e.g. 'myapp.bootstrap:container').",
    )
    check.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        help="Output format (default: text).",
    )
    check.add_argument(
        "--forbid",
        action="append",
        default=[],
        metavar="SRC:DST",
        help="Forbid transitive dependencies from SRC to DST (repeatable).",
    )
    check.add_argument(
        "--snapshot",
        default=None,
        metavar="FILE",
        help="Fail if the dependency graph differs from a saved JSON snapshot.",
    )
    check.add_argument(
        "--root",
        action="append",
        default=[],
        metavar="SERVICE",
        help="Report registered services unreachable from the given root(s).",
    )
    check.add_argument(
        "--routes",
        action="append",
        default=[],
        metavar="MODULE:APP",
        help=(
            "Validate Injected[T]/Provide(T)/Inject() parameters on an app, "
            "router, factory, or callable (repeatable)."
        ),
    )

    graph = subcommands.add_parser(
        "graph",
        help="Render the dependency graph as text, Mermaid, DOT, JSON, or HTML.",
    )
    graph.add_argument(
        "target",
        help="Container to render, as 'module:attribute'.",
    )
    graph.add_argument(
        "--format",
        choices=("text", "mermaid", "dot", "json", "html"),
        default="text",
        help="Output format (default: text).",
    )

    explain = subcommands.add_parser(
        "explain",
        help="Print the resolution tree for a single service.",
    )
    explain.add_argument(
        "target",
        help="Container to inspect, as 'module:attribute'.",
    )
    explain.add_argument(
        "service",
        help="Registered service name to explain (e.g. 'OrderService').",
    )
    explain.add_argument(
        "--name",
        default=None,
        help="Optional Named(...) qualifier.",
    )

    diff = subcommands.add_parser(
        "diff",
        help="Compare two dependency graphs (JSON snapshot file or module:attr).",
    )
    diff.add_argument("old", help="Baseline JSON snapshot path or 'module:attribute'.")
    diff.add_argument("new", help="Target JSON snapshot path or 'module:attribute'.")
    diff.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        help="Output format (default: text).",
    )
    diff.add_argument(
        "--fail-on-diff",
        action="store_true",
        help="Exit non-zero when any graph difference is detected.",
    )

    args = parser.parse_args(argv)
    if args.command == "check":
        return _check(
            args.target,
            output_format=args.format,
            forbid=args.forbid,
            snapshot=args.snapshot,
            roots=args.root,
            routes=args.routes,
        )
    if args.command == "graph":
        return _graph(args.target, output_format=args.format)
    if args.command == "explain":
        return _explain(args.target, args.service, name=args.name)
    if args.command == "diff":
        return _diff(
            args.old,
            args.new,
            output_format=args.format,
            fail_on_diff=args.fail_on_diff,
        )
    return 2  # pragma: no cover


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
