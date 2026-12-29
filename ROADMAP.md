# Roadmap

Injex stays small by design. The roadmap focuses on practical wiring, testing,
and documentation rather than framework-specific abstractions.

## Near term

- Grow recipes, migration, and example coverage from real usage patterns.
- Document common error messages and their fixes.
- Keep docs site (`site/`) and API reference in sync with core features.

## Done

- Typed `resolve` / `resolve_all` / `aresolve` overloads and strict mypy.
- Named injection via `Annotated[T, Named(...)]`.
- Sync and async resources with teardown; `close()` / `aclose()`.
- Unified `Scope` (`with` and `async with`, `container.scope()` alias).
- Function injection (`call()` / `acall()`) and auto-registration
  (`@injectable` + `scan()`).
- `Injected[T]` decorator-free injection for FastAPI, Typer/Click, and task
  runners (`injex.ext.tasks`).
- `Module(name=...)` + `Container.include()`, `Container(strict=True)`,
  `provides=[...]`, and automatic `list[T]` / `Sequence[T]` collection injection.
- CI graph contract and architecture linting: `graph("json")`, `diff_graphs()`,
  `explain()`, `forbid_dependency()`, `validate(roots=...)`, and CLI
  subcommands (`injex check`, `graph`, `explain`, `diff`).
- External-I/O test isolation: `mark_external()`, `injex.testing.isolated()`,
  positional `override(Interface, instance)`, and pytest plugin
  (`injex.ext.pytest`).
- Opt-in resolution tracing and startup profiling (`container.trace()`).
- Published the documentation site and a reproducible resolve benchmark.
- Cached dependency plans with a fast compiled path for common graphs.

## Non-goals

- No runtime dependencies in the core package (integrations live in optional
  `injex.ext.*`, installed via extras).
- No decorators required for constructor injection.
- No large configuration DSL.
