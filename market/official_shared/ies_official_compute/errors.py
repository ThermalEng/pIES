"""Lightweight exception hierarchy for official shared pure computation modules."""

from __future__ import annotations

from typing import Any


class ComputeError(Exception):
    """Base error for official shared pure computation helpers."""

    def __init__(self, message: str = "", **extra: Any) -> None:
        self.detail = message
        self.extra = dict(extra)
        super().__init__(message)


class UnitError(ValueError):
    """Unit parsing, normalization, or dimension mismatch error."""

    def __init__(self, message: str = "", **extra: Any) -> None:
        self.detail = message
        self.extra = dict(extra)
        super().__init__(message)


class UnitParseError(UnitError):
    """Non-standard unit or quantity string parsing error."""


class FinanceTripletError(ValueError):
    """Financial rule or structure evaluation error."""


class ComputationUnavailableError(RuntimeError):
    """Raised when a generator or model-lowering contract cannot be fulfilled."""

    def __init__(
        self,
        message: str = "计算能力不可用",
        *,
        reason: str = "unavailable",
        model_source: dict | None = None,
    ) -> None:
        self.reason = reason
        self.model_source = model_source
        super().__init__(message)


class ExpressionError(ValueError):
    """Base error for restricted expression parsing and dimension checking."""

    def __init__(self, message: str = "", **extra: Any) -> None:
        self.detail = message
        self.extra = dict(extra)
        super().__init__(message)


class ExpressionSyntaxError(ExpressionError):
    """Expression syntax error."""


class ExpressionSecurityError(ExpressionError):
    """Expression AST whitelist violation."""


class ExpressionCodeError(ExpressionError):
    """Unknown variable or symbol in expression."""


class ExpressionDimensionError(ExpressionError):
    """Dimension conflict in expression."""


class ExpressionTypeError(ExpressionError):
    """Type error in expression."""


class ExpressionRangeError(ExpressionError):
    """Numeric range violation in expression."""


class ExpressionRunError(ExpressionError):
    """Runtime evaluation error in expression."""
