"""Deterministic directional labels for summary market groups."""

from __future__ import annotations

import math
from statistics import median
from typing import Iterable


def classify_group_movement(
    values: Iterable[float | None],
    *,
    threshold_attention: float,
    threshold_strong: float,
) -> str:
    """Label a group by directional breadth and its median move magnitude."""
    valid = []
    for value in values:
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(number):
            valid.append(number)
    if not valid:
        return "SEM DADOS"

    movers = [value for value in valid if abs(value) >= threshold_attention]
    if not movers:
        return "ESTÁVEL"

    positive = [value for value in movers if value > 0]
    negative = [value for value in movers if value < 0]
    required_breadth = math.ceil(len(valid) * 0.6)
    if len(positive) >= required_breadth:
        direction, aligned = "ALTA", positive
    elif len(negative) >= required_breadth:
        direction, aligned = "QUEDA", negative
    else:
        return "MISTA"

    if median(abs(value) for value in aligned) >= threshold_strong:
        return f"{direction} FORTE"
    return direction
