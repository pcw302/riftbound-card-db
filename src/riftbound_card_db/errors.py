"""Errors that stop the pipeline. Each one carries a suggested fix for the user."""


class PipelineError(Exception):
    def __init__(self, message: str, fix: str) -> None:
        super().__init__(message)
        self.message = message
        self.fix = fix

    def __str__(self) -> str:
        return f"{self.message}\n  Suggested fix: {self.fix}"


class PermissionDenied(PipelineError):
    """Not allowed to see or change a collection. The command line shows it like any
    PipelineError; the web app answers it with 403 (Forbidden) instead of 400."""
