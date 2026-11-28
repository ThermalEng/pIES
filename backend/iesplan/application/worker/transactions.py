"""Short-lived database transaction helper for worker operations."""

from __future__ import annotations

from collections.abc import Callable
from typing import Concatenate

from sqlalchemy.orm import Session


def run_worker_transaction[**P, T](
    session_factory: Callable[[], Session],
    operation: Callable[Concatenate[Session, P], T],
    /,
    *args: P.args,
    **kwargs: P.kwargs,
) -> T:
    """Run one worker database operation inside a fresh short-lived session."""
    with session_factory() as db:
        return operation(db, *args, **kwargs)
