"""Errors that stop the pipeline. Each one carries a suggested fix for the user."""


class PipelineError(Exception):
    def __init__(self, message: str, fix: str) -> None:
        super().__init__(message)
        self.message = message
        self.fix = fix

    def __str__(self) -> str:
        return f"{self.message}\n  Suggested fix: {self.fix}"
