"""Run `python examples/worker.py` after installing Injex.

A timesheet can contain a duplicate entry. The next timesheet can reuse its ID.
"""

from dataclasses import dataclass

from injex import Container

# Entry ID, minutes, hourly rate in cents.
Entry = tuple[str, int, int]


class Timesheet:
    def __init__(self) -> None:
        self.entries: dict[str, tuple[int, int]] = {}


class Reports:
    def __init__(self) -> None:
        self.cents: dict[str, int] = {}


@dataclass
class CollectEntries:
    sheet: Timesheet

    def run(self, rows: list[Entry]) -> None:
        for key, minutes, rate in rows:
            charge = (minutes, rate)
            if self.sheet.entries.setdefault(key, charge) != charge:
                raise ValueError(f"Conflicting time entries for {key}")


@dataclass
class SaveReport:
    sheet: Timesheet
    reports: Reports

    def run(self, job_id: str) -> None:
        # Round each unique entry to the nearest cent.
        self.reports.cents[job_id] = sum(
            (minutes * rate + 30) // 60 for minutes, rate in self.sheet.entries.values()
        )


def run_worker(jobs: dict[str, list[Entry]]) -> dict[str, int]:
    with Container() as container:
        container.add_singleton(Reports)
        container.add_scoped(Timesheet)
        container.add_transient(CollectEntries)
        container.add_transient(SaveReport)

        for job_id, rows in jobs.items():
            # Both handlers see this job's entries. The next job starts empty.
            with container.create_scope() as scope:
                scope.resolve(CollectEntries).run(rows)
                scope.resolve(SaveReport).run(job_id)

        return container.resolve(Reports).cents


if __name__ == "__main__":
    jobs = {
        "monday": [("A", 45, 12000), ("B", 30, 9000), ("A", 45, 12000)],
        "tuesday": [("A", 15, 12000)],
    }
    print(run_worker(jobs))  # {'monday': 13500, 'tuesday': 3000}
