"""Requests for a diagnostic alert in the main window."""

from collections.abc import Callable
from dataclasses import dataclass, field
from time import monotonic


@dataclass(frozen=True)
class DiagnosticNotice:
    title: str
    content: str
    persistent: bool = False
    occurred_at: float = field(default_factory=monotonic, compare=False)
    is_current: Callable[[], bool] = field(default=lambda: True, compare=False, repr=False)
    on_shown: Callable[[], None] | None = field(default=None, compare=False, repr=False)
