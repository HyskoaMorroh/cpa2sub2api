"""Canonical priority policy shared by cpa-injector and cpa2sub2api.

Sub2API prefers lower account priority; CPA prefers higher credential priority.
A type/upstream therefore has one rank, projected to both systems with an
inverse numeric order.
"""
from __future__ import annotations

MINIMUM = 2
STEP = 6


def validate(value: int) -> bool:
    return (isinstance(value, int) and not isinstance(value, bool)
            and value >= MINIMUM and value % 2 == 0
            and (value - MINIMUM) % STEP == 0)


def sub2api_priority(rank: int) -> int:
    if rank < 0:
        raise ValueError("priority rank must be non-negative")
    return MINIMUM + rank * STEP


def cpa_priority(rank: int, total: int) -> int:
    if rank < 0 or total < 1 or rank >= total:
        raise ValueError("priority rank out of range")
    return MINIMUM + (total - 1 - rank) * STEP


def rank_from_sub2api(value: int) -> int:
    if not validate(value):
        raise ValueError("invalid Sub2API priority")
    return (value - MINIMUM) // STEP


def canonical(total: int) -> list[tuple[int, int, int]]:
    """Return (rank, Sub2API priority, CPA priority) for every upstream."""
    if total < 1:
        return []
    return [(rank, sub2api_priority(rank), cpa_priority(rank, total))
            for rank in range(total)]
