# -*- coding: utf-8 -*-
"""Kubernetes quantity parsing and byte formatting.

Only the capacity suffixes used by CSI / Kubernetes capacity fields are
supported (``Ki``/``Mi``/``Gi``/... binary and ``K``/``M``/``G`` decimal).
The parser accepts plain ``int``/``float`` bytes as well, so callers can
use either ``"10Gi"`` strings or raw byte integers.
"""

from __future__ import annotations

import re
from typing import Optional, Union

KIB = 1024
MIB = 1024 ** 2
GIB = 1024 ** 3
TIB = 1024 ** 4

_SUFFIX_FACTORS = {
    "": 1,
    "Ki": KIB,
    "Mi": MIB,
    "Gi": GIB,
    "Ti": TIB,
    "Pi": 1024 ** 5,
    # Decimal SI suffixes as accepted by Kubernetes quantity syntax.
    "k": 1000,
    "K": 1000,
    "M": 1000 ** 2,
    "G": 1000 ** 3,
    "T": 1000 ** 4,
    "P": 1000 ** 5,
}

_QUANTITY_RE = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*([A-Za-z]+)?\s*$")


def parse_quantity(value: Union[int, float, str, None]) -> Optional[int]:
    """Parse a Kubernetes-style quantity into an integer byte count.

    Returns ``None`` for ``None`` input. Raises ``ValueError`` for
    unparseable or unsupported suffixes.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("boolean is not a valid capacity quantity: %r" % (value,))
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)

    text = str(value).strip()
    match = _QUANTITY_RE.match(text)
    if not match:
        raise ValueError("invalid capacity quantity: %r" % (value,))
    number = float(match.group(1))
    suffix = match.group(2) or ""
    if suffix == "m":
        # Milli suffix (e.g. "500m" CPU) is meaningless for storage capacity.
        raise ValueError("milli suffix is not supported for capacity: %r" % (value,))
    factor = _SUFFIX_FACTORS.get(suffix)
    if factor is None:
        raise ValueError("unsupported quantity suffix %r in %r" % (suffix, value))
    return int(number * factor)


def format_bytes(num_bytes: Optional[int]) -> str:
    """Format a byte count as a compact binary quantity (e.g. ``10Gi``)."""
    if num_bytes is None:
        return "unknown"
    if not isinstance(num_bytes, (int, float)):
        raise ValueError("format_bytes expects an integer byte count")
    value = float(num_bytes)
    if value < 0:
        return str(int(num_bytes)) + "B"
    units = ("B", "Ki", "Mi", "Gi", "Ti", "Pi")
    index = 0
    while value >= 1024.0 and index < len(units) - 1:
        value /= 1024.0
        index += 1
    if index == 0:
        return "%dB" % int(num_bytes)
    rendered = "%.2f" % value
    rendered = rendered.rstrip("0").rstrip(".")
    return "%s%s" % (rendered, units[index])
