"""Opt-in resolution tracing and startup profiling.

Activated via ``with container.trace() as report:``. When inactive, Injex's
compiled fast creators run untouched with zero tracing overhead."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class TraceEvent:
    service: str
    lifestyle: str
    cached: bool
    duration_ms: float
    depth: int
    async_resolved: bool = False


@dataclass
class TraceReport:
    events: list[TraceEvent] = field(default_factory=list)

    @property
    def constructions(self) -> int:
        return sum(1 for event in self.events if not event.cached)

    @property
    def cache_hits(self) -> int:
        return sum(1 for event in self.events if event.cached)

    @property
    def total_ms(self) -> float:
        return sum(event.duration_ms for event in self.events if event.depth == 0)

    def slowest(self, n: int = 5) -> list[TraceEvent]:
        """Return the ``n`` slowest non-cached constructions, descending."""
        created = [event for event in self.events if not event.cached]
        created.sort(key=lambda event: event.duration_ms, reverse=True)
        return created[:n]

    def summary(self) -> str:
        """Render an indented timing tree of every traced resolution."""
        if not self.events:
            return "No resolutions recorded."
        lines: list[str] = []
        for event in self.events:
            indent = "  " * event.depth
            state = "cached" if event.cached else "created"
            mode = ", async" if event.async_resolved else ""
            lines.append(
                f"{indent}{event.service} [{event.lifestyle}, {state}{mode}] "
                f"{event.duration_ms:.2f}ms"
            )
        return "\n".join(lines)

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_ms": round(self.total_ms, 4),
            "constructions": self.constructions,
            "cache_hits": self.cache_hits,
            "events": [
                {
                    "service": event.service,
                    "lifestyle": event.lifestyle,
                    "cached": event.cached,
                    "duration_ms": round(event.duration_ms, 4),
                    "depth": event.depth,
                    "async": event.async_resolved,
                }
                for event in self.events
            ],
        }
