"""Check results, verdicts and exit codes."""

from __future__ import annotations

from dataclasses import dataclass, field

PASS, WARN, FAIL, NOT_EVALUABLE = "pass", "warn", "fail", "not_evaluable"
MAX_FINDINGS = 50
MAX_NOTES = 8
MAX_NOTE_CHARS = 400

EXIT_PASS, EXIT_UNTRUSTED, EXIT_USAGE = 0, 1, 2
EXIT_REGRESSION, EXIT_INCONCLUSIVE, EXIT_INTERNAL = 3, 4, 5
VERDICTS = {EXIT_PASS: "pass", EXIT_UNTRUSTED: "untrusted", EXIT_REGRESSION: "regression", EXIT_INCONCLUSIVE: "inconclusive"}


@dataclass(slots=True)
class Finding:
    id: str
    severity: str  # warn | fail
    message: str
    topic: str | None = None
    start_ns: int | None = None
    end_ns: int | None = None
    offset: int | None = None
    evidence: dict = field(default_factory=dict)


@dataclass(slots=True)
class Check:
    """One detector's outcome. `required` checks that cannot run make the whole result inconclusive."""

    id: str
    title: str
    status: str = PASS
    notes: list[str] = field(default_factory=list)
    notes_dropped: int = 0
    required: bool = False
    blocked: bool = False  # something required could not be judged
    findings: list[Finding] = field(default_factory=list)
    suppressed: int = 0

    @property
    def reason(self) -> str:
        more = f" (and {self.notes_dropped} more)" if self.notes_dropped else ""
        return "; ".join(self.notes) + more

    def note(self, text: str) -> None:
        """Keep a bounded number of explanations, however many topics are affected."""
        if len(self.notes) >= MAX_NOTES:
            self.notes_dropped += 1
        else:
            self.notes.append(text if len(text) <= MAX_NOTE_CHARS else text[:MAX_NOTE_CHARS] + "...")

    def add(self, severity: str, message: str, **kw) -> None:
        if severity == FAIL or self.status != FAIL:
            self.status = severity
        if len(self.findings) >= MAX_FINDINGS:
            self.suppressed += 1
        else:
            self.findings.append(Finding(self.id, severity, message, **kw))

    def skip(self, reason: str, required: bool = False) -> Check:
        """Record that something could not be judged, without hiding findings already made."""
        self.note(reason)
        self.required = self.required or required
        self.blocked = self.blocked or self.required
        if self.status == PASS:
            self.status = NOT_EVALUABLE
        return self


def trust_exit(checks: list[Check], strict: bool) -> int:
    bad = {FAIL, WARN} if strict else {FAIL}
    if any(c.status in bad for c in checks):
        return EXIT_UNTRUSTED
    return EXIT_INCONCLUSIVE if any(c.blocked and c.status != FAIL for c in checks) else EXIT_PASS
