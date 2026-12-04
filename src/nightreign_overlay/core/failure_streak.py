"""Report the start and end of a repeated background failure."""

import logging
from time import monotonic


class FailureStreak:
    def __init__(self, logger: logging.Logger, operation: str) -> None:
        self.logger = logger
        self.operation = operation
        self.count = 0
        self._reported = False
        self._last_report_at = float("-inf")

    def failed(self, reason: str, error: BaseException | None = None) -> None:
        if not self.count:
            now = monotonic()
            self._reported = now - self._last_report_at >= 60
            if self._reported:
                self.logger.warning("%s failed: %s", self.operation, reason, exc_info=error)
                self._last_report_at = now
        self.count += 1

    def recovered(self, *, message: str = "recovered") -> None:
        if self.count:
            if self._reported:
                self.logger.info("%s %s after %d failed attempts", self.operation, message, self.count)
            self.count = 0
