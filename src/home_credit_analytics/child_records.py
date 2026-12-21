"""Typed adapters for the two child sources, previous_application and bureau.

These extend what the parser-only change provided (which was structural framing only for
children) to full typed conversion, because loading a child table needs values. The rules
are the same approved ones: keys non-null, every non-key attribute nullable, exact decimals,
exactly-integral integers inside their type range, and no sentinel, currency or date
conversion. Child rows are kept whether or not their parent is present; nothing here looks a
parent up. The staging foreign key is safe only under a measured condition: the inventory's
section 4 shows zero unmatched rows against the *combined* train-plus-test population, and
its 338,857 covered current IDs exceed the 307,511 train IDs, so children do reference
test-cohort parents and both cohorts must load in one run. A database refusal rolls the whole
file back because one file is one transaction; no row is ever dropped.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Tuple

from . import csv_reader, source_contracts as sc, values


@dataclass(frozen=True)
class ChildRecord:
    role: str
    load_run_id: int
    source_file_id: int
    source_row_number: int
    business_key: int
    parent_key: int
    typed: Dict[str, object] = field(compare=False)
    raw: Tuple[str, ...] = field(compare=False)

    def row(self):
        return dict(self.typed)


def adapt(raw: csv_reader.RawRecord, role: sc.SourceRole) -> ChildRecord:
    if role.table not in ("stg.previous_application", "stg.bureau"):
        raise values.TypedFailure("ADAPTER_ROLE_UNSUPPORTED", role=role.name)
    if len(raw.fields) != len(role.header):
        raise values.TypedFailure("WIDTH_MISMATCH", role=role.name,
                                  ordinal=raw.source_row_number)

    typed = {}
    ordinal = raw.source_row_number
    for index, source_column in enumerate(role.header):
        target = role.target_column(source_column)
        sql_type = role.sql_type(source_column)
        typed[target] = values.coerce(raw.fields[index], sql_type, role=role.name,
                                      ordinal=ordinal, column=target)

    key_column = role.business_key[0]
    parent_column = role.parent_key[0]
    if typed.get(key_column) is None:
        raise values.TypedFailure("MISSING_KEY", role=role.name, ordinal=ordinal,
                                  column=key_column)
    if typed.get(parent_column) is None:
        # A child row without its current-application reference is a source defect, not a
        # row to discard: it is refused with its lineage so it stays visible.
        raise values.TypedFailure("MISSING_PARENT_REFERENCE", role=role.name,
                                  ordinal=ordinal, column=parent_column)

    typed["load_run_id"] = raw.load_run_id
    typed["source_file_id"] = raw.source_file_id
    typed["source_row_number"] = raw.source_row_number

    return ChildRecord(role=role.name, load_run_id=raw.load_run_id,
                       source_file_id=raw.source_file_id,
                       source_row_number=raw.source_row_number,
                       business_key=typed[key_column], parent_key=typed[parent_column],
                       typed=typed, raw=raw.fields)


def adapter_for(role: sc.SourceRole):
    return adapt if role.table in ("stg.previous_application", "stg.bureau") else None
