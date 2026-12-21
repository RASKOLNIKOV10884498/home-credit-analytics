"""Synthetic fixture helpers shared by the parser and loader tests.

Every row here is generated from the declared contract, never copied from a borrower file.
Real source rows are not read, printed or reproduced anywhere in this suite.
"""

from __future__ import annotations

import io
from typing import Dict, Optional, Sequence, Tuple

from home_credit_analytics import source_contracts as sc


def default_token(role: sc.SourceRole, column: str, ordinal: int) -> str:
    sql_type = role.sql_type(column)
    # business_key/parent_key are stated in the contract's lowercase target naming.
    target = role.target_column(column)
    key = target in role.business_key or target in role.parent_key
    if key:
        return str(1000000 + ordinal)
    if sql_type == sc.BIGINT:
        return str(700000000000 + ordinal)
    if sql_type == sc.INTEGER:
        return str(ordinal % 100)
    if sql_type == sc.SMALLINT:
        return str(ordinal % 2)
    if sql_type == sc.NUMERIC:
        return "12.5000"
    return "CAT_A"


def row_tokens(role: sc.SourceRole, ordinal: int = 1,
               overrides: Optional[Dict[str, str]] = None) -> Tuple[str, ...]:
    values = [default_token(role, column, ordinal) for column in role.header]
    for column, token in (overrides or {}).items():
        if column not in role.header:
            raise AssertionError("unknown source column %s for %s" % (column, role.name))
        values[role.header.index(column)] = token
    return tuple(values)


def csv_line(tokens: Sequence[str]) -> bytes:
    return (",".join(tokens) + "\n").encode("utf-8")


def synthetic_stream(role: sc.SourceRole, count: int = 3,
                     overrides: Optional[Dict[str, str]] = None,
                     start_ordinal: int = 1,
                     header: Optional[Sequence[str]] = None,
                     terminator: bytes = b"\n") -> io.BytesIO:
    parts = [(header if header is not None else role.header, terminator)]
    for index in range(count):
        parts.append((row_tokens(role, start_ordinal + index, overrides), terminator))
    stream = io.BytesIO()
    for tokens, end in parts:
        stream.write(csv_line(tokens).rstrip(b"\r\n") + end)
    stream.seek(0)
    return stream


def one_row_stream(role: sc.SourceRole, overrides: Optional[Dict[str, str]] = None,
                   header: Optional[Sequence[str]] = None,
                   terminator: bytes = b"\n") -> io.BytesIO:
    return synthetic_stream(role, 1, overrides=overrides, header=header,
                            terminator=terminator)


class CountingStream(io.BytesIO):
    """Records how many bytes the parser pulled, so refusal-before-read is testable."""

    def __init__(self, data: bytes):
        super(CountingStream, self).__init__(data)
        self.read_calls = 0
        self.bytes_read = 0

    def read(self, size=-1):
        self.read_calls += 1
        chunk = super(CountingStream, self).read(size)
        self.bytes_read += len(chunk)
        return chunk
