# Resolving Multiple Implementations

Use `resolve_all()` when several implementations of the same interface
should all run — for example, notification handlers, pipeline steps, or plugins.

## Example: notification handlers

```python
from injex import Container

class Notifier:
    def notify(self, message: str) -> None: ...

class EmailNotifier:
    def notify(self, message: str) -> None:
        print(f"Email: {message}")

class SlackNotifier:
    def notify(self, message: str) -> None:
        print(f"Slack: {message}")

container = Container()
container.add_singleton(Notifier, EmailNotifier)
container.add_singleton(Notifier, SlackNotifier)

notifiers = container.resolve_all(Notifier)
for notifier in notifiers:
    notifier.notify("Deployment complete")
```

`resolve_all()` returns every registered implementation in registration order.
Use it when all handlers should run, not just one.

## Automatic collection injection

You don't need to call `resolve_all()` manually inside your services. Annotate
a constructor parameter as `list[Notifier]` or `collections.abc.Sequence[Notifier]`
and Injex injects all registered implementations automatically:

```python
from collections.abc import Sequence


class AlertService:
    def __init__(self, notifiers: list[Notifier]):  # or Sequence[Notifier]
        self.notifiers = notifiers

    def alert(self, message: str) -> None:
        for notifier in self.notifiers:
            notifier.notify(message)


container.add_transient(AlertService)
container.resolve(AlertService).alert("Deployment complete")
```

## When to use multi-binding

- Fan-out notifications (email, Slack, SMS)
- Plugin systems where all plugins process an event
- Pipeline steps that all run in sequence
