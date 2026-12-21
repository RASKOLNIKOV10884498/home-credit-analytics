"""The approved operational limits, kept in one place so they cannot drift.

Breaching a limit stops work rather than
trimming data, and none of these numbers is a claim that real-load or database headroom has
been measured.
"""

from __future__ import annotations

import os
import re
import resource
import subprocess
import time
from dataclasses import dataclass

MAX_RECORD_BYTES = 1 * 1024 * 1024          # decoded logical record, parser bound
BATCH_MAX_RECORDS = 1000                    # consumer batch bound
BATCH_MAX_PAYLOAD_BYTES = 8 * 1024 * 1024   # accounted payload, whichever comes first
WARNING_RSS_BYTES = 384 * 1024 * 1024
LIMIT_RSS_BYTES = 512 * 1024 * 1024
MIN_FREE_HOST_RAM_BYTES = 1 * 1024 * 1024 * 1024
POSTGRES_STORAGE_FLOOR_BYTES = 20 * 1024 * 1024 * 1024
POSTGRES_STORAGE_WARNING_BYTES = 40 * 1024 * 1024 * 1024
WAL_RESERVE_BYTES = 4 * 1024 * 1024 * 1024
FILE_TRANSACTION_WARNING_SECONDS = 45 * 60
FILE_TRANSACTION_CANCEL_SECONDS = 60 * 60
STATEMENT_TIMEOUT = "10min"
MAX_EVENTS_PER_RUN = 1000
MAX_EVENT_DETAILS_BYTES = 16 * 1024


class LimitBreached(Exception):
    pass


class FileTransactionBudget(object):
    """Wall-clock guard for one file transaction.

    Cancellation is not confirmation of rollback: when this fires the caller must reconcile
    what actually committed, exactly as the roadmap requires.
    """

    def __init__(self, warning_seconds=FILE_TRANSACTION_WARNING_SECONDS,
                 cancel_seconds=FILE_TRANSACTION_CANCEL_SECONDS, clock=time.monotonic):
        self.warning_seconds = warning_seconds
        self.cancel_seconds = cancel_seconds
        self._clock = clock
        self.warned = False

    def check(self, started_at, rows_written):
        elapsed = self._clock() - started_at
        if elapsed >= self.cancel_seconds:
            raise LimitBreached("FILE_TRANSACTION_CANCELLED rows=%s" % rows_written)
        if elapsed >= self.warning_seconds and not self.warned:
            self.warned = True
            raise LimitBreached("FILE_TRANSACTION_WARNING rows=%s" % rows_written)


@dataclass(frozen=True)
class ResourceObservation:
    """Measured state at one ingestion admission or batch boundary.

    ``wal_max_bytes`` is the server's own ``max_wal_size`` setting, read rather than
    assumed. The two disk domains are measured on the same host filesystem because the
    PostgreSQL data volume lives on it; no server setting is changed.
    """

    host_disk_bytes: int
    postgres_disk_bytes: int
    host_free_memory_bytes: int
    peak_worker_rss_bytes: int
    wal_max_bytes: int = 0
    transaction_seconds: float = 0
    decoded_record_bytes: int = 0
    batch_records: int = 0
    batch_accounted_bytes: int = 0


def check_resources(observation: ResourceObservation):
    """Apply the approved stop limits; return warnings, raise ``LimitBreached`` on breach.

    Every number below comes from this module -- no threshold is introduced here. The
    rules mirror ``stage3_safety.check_limits`` so the loader and the recovery guard
    agree on the same approved values.
    """
    free_disk = min(observation.host_disk_bytes, observation.postgres_disk_bytes)
    if free_disk < POSTGRES_STORAGE_FLOOR_BYTES:
        raise LimitBreached("FREE_DISK_BELOW_FLOOR")
    if free_disk - observation.wal_max_bytes < WAL_RESERVE_BYTES:
        raise LimitBreached("WAL_RESERVE_BELOW_FLOOR")
    if observation.host_free_memory_bytes < MIN_FREE_HOST_RAM_BYTES:
        raise LimitBreached("FREE_HOST_RAM_BELOW_FLOOR")
    if observation.peak_worker_rss_bytes >= LIMIT_RSS_BYTES:
        raise LimitBreached("RSS_BREACH")
    if observation.peak_worker_rss_bytes >= WARNING_RSS_BYTES:
        raise LimitBreached("RSS_WARNING_STOP")
    if observation.transaction_seconds >= FILE_TRANSACTION_CANCEL_SECONDS:
        raise LimitBreached("FILE_TRANSACTION_CANCELLED")
    if observation.decoded_record_bytes > MAX_RECORD_BYTES:
        raise LimitBreached("DECODED_RECORD_OVER_LIMIT")
    if (observation.batch_records > BATCH_MAX_RECORDS or
            observation.batch_accounted_bytes > BATCH_MAX_PAYLOAD_BYTES):
        raise LimitBreached("BATCH_OVER_LIMIT")
    warnings = []
    if free_disk < POSTGRES_STORAGE_WARNING_BYTES:
        warnings.append("FREE_DISK_BELOW_WARNING")
    if observation.transaction_seconds >= FILE_TRANSACTION_WARNING_SECONDS:
        warnings.append("FILE_TRANSACTION_WARNING")
    return warnings


def free_disk_bytes(path):
    """Free bytes on the filesystem holding ``path`` (standard library only)."""
    usage = os.statvfs(path)
    return usage.f_bavail * usage.f_frsize


def peak_rss_bytes():
    """Approved macOS/Linux ``getrusage`` peak-RSS measurement, in bytes."""
    used = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return used * (1024 if os.uname().sysname == "Linux" else 1)


def free_host_memory_bytes():
    """Free host RAM available for admission, in bytes.

    Darwin: ``vm_stat``'s "Pages free" is only the kernel's small immediately-free
    pool. macOS keeps reclaimable memory in inactive, purgeable, speculative and
    compressed pages, and reports system-wide availability as a free percentage via
    ``memory_pressure -Q``. That OS-reported percentage against ``hw.memsize`` is the
    platform's own figure; counting only "Pages free" under-reports by orders of
    magnitude (tens of MiB on a host reporting >50% free) and makes the approved
    1 GiB floor refuse every run for the wrong reason.

    Linux: ``/proc/meminfo`` MemFree is unchanged and remains conservative.

    No threshold is defined here. Any failure to read or parse a standard interface
    fails closed rather than guessing.
    """
    system = os.uname().sysname
    if system == "Darwin":
        try:
            total = int(subprocess.check_output(
                ["/usr/sbin/sysctl", "-n", "hw.memsize"], text=True).strip())
            text = subprocess.check_output(["/usr/bin/memory_pressure", "-Q"],
                                           text=True)
            match = re.search(r"free percentage:\s*(\d+)\s*%", text)
            if match is None:
                raise OSError("FREE_HOST_RAM_UNREADABLE")
            percent = int(match.group(1))
            if not 0 <= percent <= 100:
                raise OSError("FREE_HOST_RAM_UNREADABLE")
            return total * percent // 100
        except (OSError, ValueError, subprocess.SubprocessError, AttributeError) as error:
            raise OSError("FREE_HOST_RAM_UNAVAILABLE") from error
    if system == "Linux":
        with open("/proc/meminfo", "r", encoding="ascii") as handle:
            for line in handle:
                if line.startswith("MemFree:"):
                    return int(line.split()[1]) * 1024
    raise OSError("FREE_HOST_RAM_UNAVAILABLE")


def parse_pg_size(text):
    """Convert a PostgreSQL size setting (1GB, 512MB, or a bare MB count) to bytes."""
    match = re.match(r"^\s*(\d+)\s*([kKmMgGtT]?[bB]?)?\s*$", text.strip())
    if not match:
        raise ValueError("PG_SIZE_UNREADABLE")
    value = int(match.group(1))
    unit = (match.group(2) or "").lower()
    if unit == "kb":
        return value * 1024
    if unit in ("mb", ""):
        return value * 1024 ** 2
    if unit == "gb":
        return value * 1024 ** 3
    if unit == "tb":
        return value * 1024 ** 4
    raise ValueError("PG_SIZE_UNREADABLE")
