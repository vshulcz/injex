# Shared graph: FastAPI + worker + tests

One composition root (`bootstrap.py`) backs an HTTP endpoint, a background
worker, and tests while `services.py` has zero `injex` imports.

What this shows:
- `ConnectionPool` is a singleton resource opened once per process and closed on shutdown.
- `Session` is a scoped resource shared by `ReceiptRepository` and `AuditLogger` within one request or job, committing on clean exit and rolling back on exception.
- `OperationContext` is supplied per request or job via `create_scope(context=...)`.
- `Mailer` is swapped in tests with `container.override(...)` without leaking into cached singletons.

Commands:

```bash
# Validate the graph in CI without opening any pool or session
python -m injex check examples.shared_graph.bootstrap:build_container
python -m injex check examples.shared_graph.bootstrap:build_container --format json

# Run the worker entrypoint (zero extra dependencies)
python -m examples.shared_graph.worker
```
