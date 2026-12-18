"""The version 1 quality report Conveyor reads: one record per check."""

from dataclasses import asdict, dataclass, field

CHECK_IDS = ("complexity", "coverage", "architecture", "suppressions")


@dataclass(frozen=True)
class Violation:
    file: str
    message: str
    line: int | None = None

    def as_json(self) -> dict:
        data = asdict(self)
        if self.line is None:
            del data["line"]
        return data


@dataclass(frozen=True)
class Check:
    id: str
    title: str
    summary: str
    violations: list[Violation] = field(default_factory=list)
    failed: bool | None = None

    @property
    def status(self) -> str:
        failed = bool(self.violations) if self.failed is None else self.failed
        return "fail" if failed else "pass"

    def as_json(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "status": self.status,
            "summary": self.summary,
            "violations": [violation.as_json() for violation in self.violations],
        }


def report(checks: list[Check]) -> dict:
    """The report for one record of each check, in the order of CHECK_IDS."""
    by_id = {check.id: check for check in checks}
    if sorted(by_id) != sorted(CHECK_IDS) or len(checks) != len(CHECK_IDS):
        raise ValueError(f"A report needs exactly one record for each of {', '.join(CHECK_IDS)}")
    return {"version": 1, "checks": [by_id[id].as_json() for id in CHECK_IDS]}
