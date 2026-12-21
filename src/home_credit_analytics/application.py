"""The train/test application adapter.

Cohort comes from the source role only. A training TARGET must be present and exactly 0 or
1; a test record gets target NULL because its file has no TARGET column at all -- never a
borrowed submission prediction and never a label inferred from a feature. Raw tokens stay
available alongside the typed values so nothing is cleaned away.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Optional, Tuple

from . import csv_reader, source_contracts as sc, values

_APPLICATION = sc.APPLICATION_TRAIN  # the type catalog is shared by both cohorts


@dataclass(frozen=True)
class ApplicationRecord:
    role: str
    cohort: str
    load_run_id: int
    source_file_id: int
    source_row_number: int
    sk_id_curr: int
    target: Optional[int]
    typed: Dict[str, object] = field(compare=False)
    raw: Tuple[str, ...] = field(compare=False)

    def row(self):
        """Typed source fields plus lineage and cohort, keyed by staging column name."""
        return dict(self.typed)


def adapt(raw: csv_reader.RawRecord, role: sc.SourceRole) -> ApplicationRecord:
    if role.table != "stg.application":
        raise values.TypedFailure("ADAPTER_ROLE_UNSUPPORTED", role=role.name)
    if role.cohort not in ("train", "test"):
        raise values.TypedFailure("ADAPTER_ROLE_UNSUPPORTED", role=role.name)
    if len(raw.fields) != len(role.header):
        raise values.TypedFailure("WIDTH_MISMATCH", role=role.name,
                                  ordinal=raw.source_row_number)

    typed = {}
    ordinal = raw.source_row_number
    for index, source_column in enumerate(role.header):
        target = role.target_column(source_column)
        token = raw.fields[index]
        sql_type = _APPLICATION.sql_type(source_column)
        if target == "target":
            continue  # handled by the cohort rule below
        typed[target] = values.coerce(token, sql_type, role=role.name,
                                      ordinal=ordinal, column=target)

    key = typed.get("sk_id_curr")
    if key is None:
        raise values.TypedFailure("MISSING_KEY", role=role.name, ordinal=ordinal,
                                  column="sk_id_curr")

    if role.cohort == "train":
        token = raw.fields[role.header.index("TARGET")]
        if token == "":
            raise values.TypedFailure("TARGET_MISSING", role=role.name, ordinal=ordinal,
                                      column="target")
        target = values.to_integer(token, sc.SMALLINT, role=role.name, ordinal=ordinal,
                                   column="target")
        if target not in (0, 1):
            # No NULL, zero or 0.5 replacement is made for an out-of-domain label.
            raise values.TypedFailure("TARGET_DOMAIN", role=role.name, ordinal=ordinal,
                                      column="target")
    else:
        target = None

    typed["cohort"] = role.cohort
    typed["target"] = target
    typed["load_run_id"] = raw.load_run_id
    typed["source_file_id"] = raw.source_file_id
    typed["source_row_number"] = raw.source_row_number

    return ApplicationRecord(role=role.name, cohort=role.cohort,
                             load_run_id=raw.load_run_id,
                             source_file_id=raw.source_file_id,
                             source_row_number=raw.source_row_number,
                             sk_id_curr=key, target=target, typed=typed, raw=raw.fields)
