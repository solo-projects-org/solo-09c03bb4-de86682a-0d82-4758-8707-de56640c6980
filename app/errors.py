"""Domain-level exceptions with messages safe to show to editors."""
from __future__ import annotations


class LeagueError(Exception):
    """Base class for expected, user-facing failures."""


class ValidationError(LeagueError):
    """The submitted data is invalid.  Nothing was written."""

    def __init__(self, message: str, details: list[str] | None = None):
        super().__init__(message)
        self.message = message
        self.details = details or []


class ConflictError(LeagueError):
    """The report changed while the editor was working.  Nothing was written."""


class NotFoundError(LeagueError):
    """The requested report / version / fixture does not exist."""


class CalculationError(LeagueError):
    """The optimiser could not prove an answer.  No partial answer is shown."""
