"""Source discovery, fingerprint manifests and change-detection tests (file-only, no database)."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unittest

import support
from home_credit_analytics import source_contracts as sc
from home_credit_analytics import sources as _sources


def write_file(directory, role, count=3, overrides=None):
    raw = support.synthetic_stream(role, count=count, overrides=overrides).getvalue()
    path = os.path.join(directory, role.filename)
    with open(path, "wb") as handle:
        handle.write(raw)
    return path


class FingerprintTest(unittest.TestCase):
    def test_fingerprint_is_streaming_sha256_and_size(self):
        payload = b"a,b,c\n1,2,3\n4,5,6\n"
        with tempfile.NamedTemporaryFile(suffix=".csv", delete=False) as handle:
            handle.write(payload)
            name = handle.name
        try:
            sha, size = _sources.fingerprint(name)
            self.assertEqual(size, len(payload))
            self.assertEqual(sha, hashlib.sha256(payload).hexdigest())
        finally:
            os.unlink(name)

    def test_identical_manifest_digest_for_identical_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            for name, role in ((n, sc.role_for(n)) for n in _sources.R1_FILES):
                write_file(directory, role)
            m1 = _sources.discover(directory).manifest_digest()
            m2 = _sources.discover(directory).manifest_digest()
            self.assertEqual(m1, m2)
            self.assertEqual(len(m1), 64)


class DiscoverTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp()
        self.paths = {name: write_file(self.directory, role)
                      for name, role in ((n, sc.role_for(n)) for n in _sources.R1_FILES)}

    def tearDown(self):
        for entry in os.listdir(self.directory):
            os.unlink(os.path.join(self.directory, entry))
        os.rmdir(self.directory)

    def test_discovery_fingerprints_and_validates_all_four(self):
        manifest = _sources.discover(self.directory)
        self.assertEqual([s.file_name for s in manifest.files], list(_sources.R1_FILES))
        for state in manifest.files:
            with open(state.path, "rb") as handle:
                expected = hashlib.sha256(handle.read()).hexdigest()
            self.assertEqual(state.sha256, expected)
            self.assertEqual(state.expected_records, _sources.EXPECTED_RECORDS[state.file_name])

    def test_discovery_rejects_a_missing_approved_file(self):
        os.unlink(os.path.join(self.directory, "bureau.csv"))
        with self.assertRaises(_sources.SourceError):
            _sources.discover(self.directory)

    def test_deferred_files_are_never_selected(self):
        manifest = _sources.discover(self.directory)
        for deferred in _sources.DEFERRED_FILES:
            self.assertNotIn(deferred, {s.file_name for s in manifest.files})

    def test_manifest_written_with_0600_permissions(self):
        manifest = _sources.discover(self.directory)
        target = os.path.join(self.directory, "manifest.json")
        _sources.write_manifest(manifest, target)
        self.assertEqual(os.stat(target).st_mode & 0o777, 0o600)


class ManifestCompareTest(unittest.TestCase):
    def test_matching_manifest_passes(self):
        with tempfile.TemporaryDirectory() as directory:
            for name, role in ((n, sc.role_for(n)) for n in _sources.R1_FILES):
                write_file(directory, role)
            manifest = _sources.discover(directory)
            target = os.path.join(directory, "manifest.json")
            _sources.write_manifest(manifest, target)
            _sources.discover(directory, manifest_path=target)  # must not raise

    def test_changed_fingerprint_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            for name, role in ((n, sc.role_for(n)) for n in _sources.R1_FILES):
                write_file(directory, role)
            manifest = _sources.discover(directory)
            target = os.path.join(directory, "manifest.json")
            _sources.write_manifest(manifest, target)
            # Now change one source file's content (but keep a valid header).
            path = os.path.join(directory, "bureau.csv")
            with open(path, "ab") as handle:
                handle.write(b"999,1,active,cur,0,0,0,0,0,0,0,0,0,0,type,0,0\n")
            with self.assertRaises(_sources.ManifestMismatch):
                _sources.discover(directory, manifest_path=target)


class VerifiedStreamTest(unittest.TestCase):
    def test_unchanged_stream_verifies(self):
        payload = support.synthetic_stream(sc.BUREAU, count=3).getvalue()
        with tempfile.NamedTemporaryFile(suffix=".csv", delete=False) as handle:
            handle.write(payload)
            name = handle.name
        sha = hashlib.sha256(payload).hexdigest()
        try:
            with _sources.VerifiedStream(name, sha, len(payload)) as stream:
                data = stream.read()
                self.assertEqual(data, payload)
                stream.verify()  # must not raise
            self.assertEqual(stream.bytes_read, len(payload))
        finally:
            os.unlink(name)

    def test_changed_file_is_detected_before_commit(self):
        payload = support.synthetic_stream(sc.BUREAU, count=3).getvalue()
        with tempfile.NamedTemporaryFile(suffix=".csv", delete=False) as handle:
            handle.write(payload)
            name = handle.name
        sha = hashlib.sha256(payload).hexdigest()
        try:
            with _sources.VerifiedStream(name, sha, len(payload)) as stream:
                stream.read(10)  # partial read; stream is open
                # Simulate the file changing under us after registration.
                with open(name, "ab") as tail:
                    tail.write(b"\n")
                with self.assertRaises(_sources.SourceChanged):
                    stream.verify()
        finally:
            os.unlink(name)


if __name__ == "__main__":
    unittest.main()
