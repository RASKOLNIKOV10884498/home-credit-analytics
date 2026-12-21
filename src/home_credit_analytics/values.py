"""Exact source-token conversion: no float, no rounding, no cleaning.

Every rule here comes from the approved contract: NUMERIC keeps the exact finite decimal
value with no precision or scale imposed, integer columns must be *exactly* integral and
inside the signed range of their approved PostgreSQL type before conversion, and everything
else stays the source string. Empty is not the same thing as a coded value: only an empty
field becomes NULL, while ``XNA``, ``XAP``, ``X``, ``Unknown``, ``0``, a negative amount and
a sentinel offset such as ``365243`` are retained exactly as supplied.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from . import csv_reader, source_contracts as sc

# A plain decimal token, optionally signed, optionally with an exponent. Deliberately no
# NaN/Infinity alternation: those are not source money and are rejected on purpose.
_DECIMAL_TOKEN = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")

_RANGES = {
    sc.SMALLINT: sc.SMALLINT_RANGE,
    sc.INTEGER: sc.INTEGER_RANGE,
    sc.BIGINT: sc.BIGINT_RANGE,
}


class TypedFailure(csv_reader.ParseFailure):
    pass


def _fail(reason, role, ordinal, column):
    raise TypedFailure(reason, role=role, ordinal=ordinal, column=column)


def to_decimal(token, role=None, ordinal=None, column=None):
    # The lexical contract above is what keeps non-finite tokens out: NaN and Infinity have
    # no form this grammar accepts, so no separate finiteness branch is needed.
    if not _DECIMAL_TOKEN.match(token):
        _fail("NUMERIC_MALFORMED", role, ordinal, column)
    try:
        return Decimal(token)
    except InvalidOperation:
        _fail("NUMERIC_MALFORMED", role, ordinal, column)


def to_integer(token, sql_type, role=None, ordinal=None, column=None):
    value = to_decimal(token, role=role, ordinal=ordinal, column=column)
    if value != value.to_integral_value():
        _fail("INTEGER_FRACTIONAL", role, ordinal, column)
    low, high = _RANGES[sql_type]
    integer = int(value)
    if not (low <= integer <= high):
        _fail("INTEGER_OVERFLOW", role, ordinal, column)
    return integer


def coerce(token, sql_type, role=None, ordinal=None, column=None):
    """Convert one decoded field; an empty token is NULL for every approved type."""
    if token == "":
        return None
    if sql_type == sc.TEXT:
        return token
    if sql_type == sc.NUMERIC:
        return to_decimal(token, role=role, ordinal=ordinal, column=column)
    return to_integer(token, sql_type, role=role, ordinal=ordinal, column=column)
