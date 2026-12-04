"""Requests for a diagnostic alert in the main window."""

from dataclasses import dataclass, field
from time import monotonic


@dataclass(frozen=True)
class DiagnosticNotice:
    title: str
    content: str
    persistent: bool = False
    occurred_at: float = field(default_factory=monotonic, compare=False)
