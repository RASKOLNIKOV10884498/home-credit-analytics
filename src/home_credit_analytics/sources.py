"""R1 source discovery, fingerprint manifests and source-change detection.

The four R1 inputs are an explicit, ordered registry -- never a directory glob. This
module answers "are the sources ready" before any run identity is created, and wraps the
read stream so a file that changes while it is being ingested cannot be registered under
a fingerprint taken before the change.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, replace
from typing import Dict, List, Mapping, Optional, Tuple

from . import csv_reader, source_contracts as sc

# Execution order is load-bearing: the child foreign keys reference stg.application
# within the same run, so the two application cohorts must commit first.
R1_FILES: Tuple[str, ...] = (
    "application_train.csv",
    "application_test.csv",
    "previous_application.csv",
    "bureau.csv",
)

# Assessed record counts from docs/DATASET_INVENTORY.md section 2. These are expectations
# used for reconciliation only; they are not resource thresholds and never trim a file.
EXPECTED_RECORDS: Mapping[str, int] = {
    "application_train.csv": 307511,
    "application_test.csv": 48744,
    "previous_application.csv": 1670214,
    "bureau.csv": 1716428,
}

# Stage 7 histories: deliberately not selectable, never discovered.
DEFERRED_FILES: Tuple[str, ...] = (
    "bureau_balance.csv",
    "POS_CASH_balance.csv",
    "credit_card_balance.csv",
    "installments_payments.csv",
)

MANIFEST_TYPE = "home-credit-r1-source-fingerprints"
FINGERPRINT_CHUNK = 1024 * 1024


class SourceError(Exception):
    """A source-readiness refusal. Refusing writes nothing."""


class SourceChanged(SourceError):
    """A file changed after its fingerprint was recorded."""


class ManifestMismatch(SourceError):
    """A recorded fingerprint manifest does not match the current sources."""


@dataclass(frozen=True)
class SourceState:
    file_name: str
    path: str
    size_bytes: int
    sha256: str
    expected_records: int
    header: Tuple[str, ...]
    readable: bool = True

    def as_manifest_entry(self) -> dict:
        return {"file_name": self.file_name, "size_bytes": self.size_bytes,
                "sha256": self.sha256}


@dataclass(frozen=True)
class SourceManifest:
    manifest_type: str
    generated_at_utc: str
    source_directory: str
    files: Tuple[SourceState, ...]
    deferred_files_excluded: Tuple[str, ...] = DEFERRED_FILES
    manifest_sha256: str = ""
    manifest_path: Optional[str] = None

    def by_name(self) -> Dict[str, SourceState]:
        return {entry.file_name: entry for entry in self.files}

    def manifest_digest(self) -> str:
        """Stable identity of the whole input set, used as the run identity."""
        digest = hashlib.sha256()
        for state in self.files:
            digest.update(("%s|%d|%s\n" % (state.file_name, state.size_bytes,
                                           state.sha256)).encode("utf-8"))
        return digest.hexdigest()


def fingerprint(path: str) -> Tuple[str, int]:
    """Streaming SHA-256 and exact byte size. Delegates to no other implementation."""
    digest = hashlib.sha256()
    total = 0
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(FINGERPRINT_CHUNK), b""):
            total += len(chunk)
            digest.update(chunk)
    return digest.hexdigest(), total


def validate_header(path: str, role: sc.SourceRole) -> Tuple[str, ...]:
    """Validate the ordered header against the contract without reading data records."""
    with open(path, "rb") as handle:
        frames = csv_reader.SourceStream(handle, role=role.name).frames()
        try:
            first = next(frames)
        except StopIteration:
            raise SourceError("EMPTY_SOURCE %s" % role.filename)
    return csv_reader.validate_header(role, first)


def discover(directory: str, manifest_path: Optional[str] = None,
             timestamp: str = "not-recorded") -> SourceManifest:
    """Locate, read-check, fingerprint and structurally validate the four R1 inputs."""
    if not os.path.isdir(directory):
        raise SourceError("SOURCE_DIRECTORY_MISSING %s" % directory)
    states: List[SourceState] = []
    for name in R1_FILES:
        path = os.path.join(directory, name)
        if not os.path.isfile(path):
            raise SourceError("SOURCE_MISSING %s" % name)
        if not os.access(path, os.R_OK):
            raise SourceError("SOURCE_UNREADABLE %s" % name)
        role = sc.role_for(name)
        try:
            header = validate_header(path, role)
        except csv_reader.ParseFailure as error:
            raise SourceError("HEADER_INVALID %s %s" % (name, error))
        sha, size = fingerprint(path)
        states.append(SourceState(file_name=name, path=path, size_bytes=size,
                                  sha256=sha, expected_records=EXPECTED_RECORDS[name],
                                  header=header))
    manifest = SourceManifest(manifest_type=MANIFEST_TYPE, generated_at_utc=timestamp,
                              source_directory=os.path.abspath(directory),
                              files=tuple(states), manifest_path=manifest_path)
    manifest = replace(manifest, manifest_sha256=manifest.manifest_digest())
    if manifest_path:
        compare_with_manifest(manifest, manifest_path)
    return manifest


def compare_with_manifest(manifest: SourceManifest, path: str) -> None:
    """Refuse if any recorded fingerprint or size differs from the current sources."""
    with open(path, "r", encoding="utf-8") as handle:
        recorded = json.load(handle)
    if recorded.get("manifest_type") != MANIFEST_TYPE:
        raise ManifestMismatch("MANIFEST_TYPE %r" % recorded.get("manifest_type"))
    entries = {entry["file_name"]: entry for entry in recorded.get("files", [])}
    if set(entries) != set(R1_FILES):
        raise ManifestMismatch("MANIFEST_SCOPE %s" % sorted(entries))
    for state in manifest.files:
        expected = entries[state.file_name]
        if (expected.get("sha256") != state.sha256 or
                int(expected.get("size_bytes", -1)) != state.size_bytes):
            raise ManifestMismatch("FINGERPRINT_CHANGED %s" % state.file_name)
    for name in DEFERRED_FILES:
        if name in entries:
            raise ManifestMismatch("DEFERRED_FILE_IN_MANIFEST %s" % name)


def write_manifest(manifest: SourceManifest, path: str) -> None:
    """Write a 0600 manifest outside the repository. Never writes source files."""
    payload = {
        "manifest_type": manifest.manifest_type,
        "generated_at_utc": manifest.generated_at_utc,
        "source_directory": manifest.source_directory,
        "r1_scope": "four approved R1 inputs only",
        "manifest_sha256": manifest.manifest_sha256,
        "files": [state.as_manifest_entry() for state in manifest.files],
        "deferred_files_excluded": list(manifest.deferred_files_excluded),
    }
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, sort_keys=True)
        handle.write("\n")
    os.chmod(path, 0o600)


class VerifiedStream(object):
    """Read-through wrapper that proves the bytes ingested match the registered file.

    The fingerprint is computed over the bytes actually consumed, not over a second pass
    that could observe a changed file. ``verify()`` must be called before the file's
    transaction commits so a mismatch still rolls the whole file back.
    """

    def __init__(self, path: str, expected_sha256: str, expected_size: int):
        self._handle = open(path, "rb")
        self.expected_sha256 = expected_sha256
        self.expected_size = expected_size
        self._digest = hashlib.sha256()
        self.bytes_read = 0
        stat = os.fstat(self._handle.fileno())
        self._initial = (stat.st_size, stat.st_mtime_ns, stat.st_ino, stat.st_dev)

    def read(self, size: int = -1):
        chunk = self._handle.read(size)
        if chunk:
            self._digest.update(chunk)
            self.bytes_read += len(chunk)
        return chunk

    def verify(self) -> None:
        # Drain any remainder so the digest covers the exact bytes registered.
        for chunk in iter(lambda: self._handle.read(FINGERPRINT_CHUNK), b""):
            self._digest.update(chunk)
            self.bytes_read += len(chunk)
        stat = os.fstat(self._handle.fileno())
        if (stat.st_size, stat.st_mtime_ns, stat.st_ino, stat.st_dev) != self._initial:
            raise SourceChanged("SOURCE_CHANGED_DURING_INGEST")
        if self.bytes_read != self.expected_size:
            raise SourceChanged("SOURCE_SIZE_CHANGED %d != %d" %
                                (self.bytes_read, self.expected_size))
        if self._digest.hexdigest() != self.expected_sha256:
            raise SourceChanged("SOURCE_FINGERPRINT_CHANGED")

    def close(self) -> None:
        self._handle.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.close()
        return False
