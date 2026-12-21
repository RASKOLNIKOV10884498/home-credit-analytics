"""Bounded, quote-aware logical framing and strict CSV decoding.

The parser never materialises a source: it reads fixed-size byte chunks, frames one
logical record at a time, and refuses a frame larger than ``MAX_FRAME_BYTES`` before it can
accumulate further. Framing happens on bytes, which is safe for UTF-8 because the
structural characters (comma, double quote, CR, LF) are all single-byte ASCII and cannot
appear inside a multi-byte sequence; the frame is then decoded strictly, so a sequence
split across chunks is handled by the framing buffer rather than by the decoder.

Failure reporting is deliberately sanitised: role, ordinal, column and a stable reason, and
never a raw token, row or stream dump.
"""

from __future__ import annotations

import csv
import io
import os
import resource
import time
from dataclasses import dataclass
from typing import Iterator, Optional, Sequence, Tuple

from . import source_contracts as sc

CHUNK_BYTES = 64 * 1024
MAX_FRAME_BYTES = 1024 * 1024          # 1 MiB decoded logical-record bound
WARNING_RSS_BYTES = 384 * 1024 * 1024  # approved warning threshold
LIMIT_RSS_BYTES = 512 * 1024 * 1024    # approved stop threshold
OBSERVATION_RECORDS = 1000
OBSERVATION_SECONDS = 2.0


class ParseFailure(Exception):
    """A sanitised structural or resource failure."""

    def __init__(self, reason, role=None, ordinal=None, column=None):
        self.reason = reason
        self.role = role
        self.ordinal = ordinal
        self.column = column
        detail = [reason]
        if role is not None:
            detail.append("role=%s" % role)
        if ordinal is not None:
            detail.append("ordinal=%s" % ordinal)
        if column is not None:
            detail.append("column=%s" % column)
        super(ParseFailure, self).__init__(" ".join(detail))


@dataclass(frozen=True)
class RawRecord:
    role: str
    load_run_id: int
    source_file_id: int
    source_row_number: int
    fields: Tuple[str, ...]


def _check_lineage(value: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ParseFailure("LINEAGE_NOT_INTEGER column=%s" % name)
    low, high = sc.BIGINT_RANGE
    if not (low <= value <= high):
        raise ParseFailure("LINEAGE_OUT_OF_BIGINT_RANGE column=%s" % name)
    return value


class ResourceWatch(object):
    """Peak worker RSS observation on the approved macOS byte measurement.

    Synthetic tests inject a clock and a measurer; injected observations are not evidence
    about a real load, and a blocked external call is not sampled between records.
    """

    def __init__(self, clock=time.monotonic, measurer=None, records=OBSERVATION_RECORDS,
                 seconds=OBSERVATION_SECONDS):
        self._clock = clock
        self._measurer = measurer or (lambda: resource.getrusage(
            resource.RUSAGE_SELF).ru_maxrss * (1024 if os.uname().sysname == "Linux" else 1))
        self.records = records
        self.seconds = seconds
        self.last_observation = None
        self.last_record_count = 0
        self.peak_bytes = 0
        self.warnings = []

    def observe(self, record_count, ordinal):
        crossed_records = record_count - self.last_record_count >= self.records
        elapsed = (self.last_observation is None
                   or self._clock() - self.last_observation >= self.seconds)
        if not (crossed_records or elapsed):
            return
        self.last_observation = self._clock()
        self.last_record_count = record_count
        used = self._measurer()
        self.peak_bytes = max(self.peak_bytes, used)
        if used >= LIMIT_RSS_BYTES:
            raise ParseFailure("RSS_BREACH", ordinal=ordinal)
        if used >= WARNING_RSS_BYTES:
            self.warnings.append(ordinal)


class SourceStream(object):
    """Frames logical CSV records out of a binary stream with a bounded buffer."""

    def __init__(self, stream, chunk_bytes=CHUNK_BYTES, role=None):
        self._stream = stream
        self._chunk = chunk_bytes
        self._role = role

    def frames(self):
        buffer = bytearray()
        in_quotes = False
        while True:
            chunk = self._stream.read(self._chunk)
            if chunk == b"":
                break
            for index in range(len(chunk)):
                byte = chunk[index:index + 1]
                buffer += byte
                if len(buffer) > MAX_FRAME_BYTES:
                    # Stop rather than truncate, and do so before accumulating further.
                    raise ParseFailure("FRAME_OVER_LIMIT", role=self._role)
                if byte == b'"':
                    in_quotes = not in_quotes
                elif byte == b"\n" and not in_quotes:
                    # LF and CRLF are both record endings here; csv parses the trailing
                    # carriage return inside the frame, so nothing is stripped and no
                    # quoted content can be damaged.
                    frame = bytes(buffer)
                    del buffer[:]
                    in_quotes = False
                    yield frame
        if in_quotes:
            raise ParseFailure("UNTERMINATED_QUOTE", role=self._role)
        if buffer:
            # A final record with no terminator is still a record.
            yield bytes(buffer)


def decode_frame(frame: bytes, role=None, ordinal=None) -> Tuple[str, ...]:
    """Strictly decode one framed record into its field tuple."""
    try:
        text = frame.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        raise ParseFailure("INVALID_UTF8", role=role, ordinal=ordinal)

    previous_limit = csv.field_size_limit()
    try:
        csv.field_size_limit(MAX_FRAME_BYTES + 1024)
        rows = list(csv.reader(io.StringIO(text), strict=True))
    except csv.Error as error:
        raise ParseFailure("CSV_ERROR reason=%s" % error.__class__.__name__,
                           role=role, ordinal=ordinal)
    finally:
        csv.field_size_limit(previous_limit)

    if not rows or rows[0] == []:
        raise ParseFailure("BLANK_RECORD", role=role, ordinal=ordinal)
    if len(rows) > 1:
        # An unquoted newline inside a frame would mean the framing is wrong, not the file.
        raise ParseFailure("FRAMING_SPLIT", role=role, ordinal=ordinal)
    return tuple(rows[0])


def validate_header(role: sc.SourceRole, frame: bytes) -> Tuple[str, ...]:
    header = decode_frame(frame, role=role.name, ordinal=0)
    if header == role.header:
        return header
    if len(header) != len(role.header):
        raise ParseFailure("HEADER_WIDTH expected=%d observed=%d" % (
            len(role.header), len(header)), role=role.name, ordinal=0)
    for index, (expected, observed) in enumerate(zip(role.header, header)):
        if expected != observed:
            raise ParseFailure("HEADER_MISMATCH position=%d" % index,
                               role=role.name, ordinal=0, column=expected)
    raise ParseFailure("HEADER_MISMATCH", role=role.name, ordinal=0)


def parse_records(stream, role: sc.SourceRole, load_run_id: int, source_file_id: int,
                  watch: Optional[ResourceWatch] = None,
                  chunk_bytes: int = CHUNK_BYTES) -> Iterator[RawRecord]:
    """Yield raw records with original lineage; the header is never numbered."""
    if not isinstance(role, sc.SourceRole):
        raise ParseFailure("ROLE_REQUIRED")
    _check_lineage(load_run_id, "load_run_id")
    _check_lineage(source_file_id, "source_file_id")
    if watch is None:
        watch = ResourceWatch()

    framed = SourceStream(stream, chunk_bytes=chunk_bytes, role=role.name)
    iterator = framed.frames()
    try:
        first = next(iterator)
    except StopIteration:
        raise ParseFailure("EMPTY_STREAM", role=role.name)

    validate_header(role, first)

    ordinal = 0
    emitted = 0
    for frame in iterator:
        ordinal += 1
        fields = decode_frame(frame, role=role.name, ordinal=ordinal)
        if len(fields) != len(role.header):
            raise ParseFailure("WIDTH_MISMATCH expected=%d observed=%d" % (
                len(role.header), len(fields)), role=role.name, ordinal=ordinal)
        watch.observe(emitted + 1, ordinal)
        emitted += 1
        yield RawRecord(role=role.name, load_run_id=load_run_id,
                        source_file_id=source_file_id, source_row_number=ordinal,
                        fields=fields)
