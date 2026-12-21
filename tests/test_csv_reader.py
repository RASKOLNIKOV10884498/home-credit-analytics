"""Structural parser tests: framing, ordinals, bounds, lineage and sanitised failures.

All inputs are synthetic in-memory streams; no borrower row is read or reproduced.
"""

from __future__ import annotations

import csv
import io
import unittest

import support
from home_credit_analytics import csv_reader, source_contracts as sc

ROLE = sc.PREVIOUS_APPLICATION          # 37 columns -- the narrowest typed child
TEXT_COLUMN = "NAME_CONTRACT_TYPE"


def header_frame(role=ROLE, terminator=b"\n"):
    return (",".join(role.header) + terminator.decode("utf-8")).encode("utf-8")


def data_frame(role, tokens, terminator=b"\n"):
    return (",".join(tokens) + terminator.decode("utf-8")).encode("utf-8")


def stream(*frames):
    return io.BytesIO(b"".join(frames))


def parse_frames(frames, role=ROLE, run_id=7, file_id=11, chunk=None, watch=None):
    kwargs = {}
    if chunk is not None:
        kwargs["chunk_bytes"] = chunk
    return list(csv_reader.parse_records(io.BytesIO(b"".join(frames)), role, run_id,
                                         file_id, watch=watch, **kwargs))


class HeaderSelectionTest(unittest.TestCase):
    def test_exact_header_with_no_data_rows_is_accepted(self):
        self.assertEqual(parse_frames([header_frame()]), [])

    def test_reordered_header_fails(self):
        reordered = (ROLE.header[1], ROLE.header[0]) + ROLE.header[2:]
        with self.assertRaises(csv_reader.ParseFailure) as caught:
            parse_frames([data_frame(ROLE, reordered)])
        self.assertEqual(caught.exception.reason, "HEADER_MISMATCH position=0")
        self.assertEqual(caught.exception.role, "previous_application")

    def test_extra_column_fails_on_header_width(self):
        frame = data_frame(ROLE, list(ROLE.header) + ["EXTRA"])
        with self.assertRaises(csv_reader.ParseFailure) as caught:
            parse_frames([frame])
        self.assertTrue(caught.exception.reason.startswith("HEADER_WIDTH"))

    def test_case_change_fails(self):
        frame = data_frame(ROLE, ["sk_id_prev"] + list(ROLE.header[1:]))
        with self.assertRaises(csv_reader.ParseFailure) as caught:
            parse_frames([frame])
        self.assertEqual(caught.exception.reason, "HEADER_MISMATCH position=0")

    def test_target_in_a_test_header_is_rejected(self):
        frame = data_frame(sc.APPLICATION_TEST, list(sc.APPLICATION_TEST_HEADER) + ["TARGET"])
        with self.assertRaises(csv_reader.ParseFailure):
            parse_frames([frame], role=sc.APPLICATION_TEST)

    def test_empty_stream_fails(self):
        with self.assertRaises(csv_reader.ParseFailure) as caught:
            parse_frames([])
        self.assertEqual(caught.exception.reason, "EMPTY_STREAM")

    def test_a_role_name_string_is_refused_before_any_byte_is_read(self):
        source = support.CountingStream(b"x" * 100)
        with self.assertRaises(csv_reader.ParseFailure) as caught:
            list(csv_reader.parse_records(source, "previous_application.csv", 7, 11))
        self.assertEqual(caught.exception.reason, "ROLE_REQUIRED")
        self.assertEqual(source.read_calls, 0)

    def test_invalid_lineage_is_refused_before_any_byte_is_read(self):
        source = support.CountingStream(b"x" * 100)
        with self.assertRaises(csv_reader.ParseFailure) as caught:
            list(csv_reader.parse_records(source, ROLE, 7, 1.5))
        self.assertEqual(caught.exception.reason, "LINEAGE_NOT_INTEGER column=source_file_id")
        self.assertEqual(source.read_calls, 0)


class OrdinalAndLineageTest(unittest.TestCase):
    def build(self, count=3, role=ROLE):
        return [header_frame(role)] + [data_frame(role, support.row_tokens(role, i))
                                       for i in range(1, count + 1)]

    def test_ordinals_start_at_one_and_exclude_the_header(self):
        records = parse_frames(self.build())
        self.assertEqual([r.source_row_number for r in records], [1, 2, 3])
        self.assertTrue(all(r.role == "previous_application" for r in records))

    def test_supplied_lineage_is_carried_unchanged(self):
        records = parse_frames(self.build(1), run_id=9007199254740993, file_id=42)
        self.assertEqual((records[0].load_run_id, records[0].source_file_id),
                         (9007199254740993, 42))

    def test_selection_after_parsing_keeps_the_original_ordinal(self):
        records = parse_frames(self.build(101))
        selected = [r for r in records if r.source_row_number == 101]
        self.assertEqual(len(selected), 1)
        self.assertEqual(selected[0].source_row_number, 101)

    def test_lineage_must_be_bigint_integers(self):
        frames = self.build(1)
        bad_values = (None, 1.5, "7", True, sc.BIGINT_RANGE[0] - 1, sc.BIGINT_RANGE[1] + 1)
        for bad in bad_values:
            with self.subTest(run_id=repr(bad)):
                with self.assertRaises(csv_reader.ParseFailure) as caught:
                    list(csv_reader.parse_records(io.BytesIO(b"".join(frames)), ROLE, bad, 11))
                self.assertIn("LINEAGE", caught.exception.reason)
        for bad in bad_values:
            with self.subTest(source_file_id=repr(bad)):
                with self.assertRaises(csv_reader.ParseFailure) as caught:
                    list(csv_reader.parse_records(io.BytesIO(b"".join(frames)), ROLE, 7, bad))
                self.assertIn("LINEAGE", caught.exception.reason)

    def test_deterministic_replay(self):
        frames = self.build(3)
        first = [(r.source_row_number, r.fields) for r in parse_frames(frames)]
        second = [(r.source_row_number, r.fields) for r in parse_frames(frames)]
        self.assertEqual(first, second)


class FramingTest(unittest.TestCase):
    def token_with(self, quoted_text):
        tokens = list(support.row_tokens(ROLE))
        tokens[ROLE.header.index(TEXT_COLUMN)] = quoted_text
        return tokens

    def test_quoted_multiline_field_is_one_logical_record(self):
        frames = [header_frame(), data_frame(ROLE, self.token_with('"multi\nline,value"'))]
        records = parse_frames(frames)
        self.assertEqual(len(records), 1)
        index = ROLE.header.index(TEXT_COLUMN)
        self.assertEqual(records[0].fields[index], "multi\nline,value")
        self.assertEqual(records[0].source_row_number, 1)

    def test_doubled_quotes_and_embedded_comma_survive(self):
        frames = [header_frame(), data_frame(ROLE, self.token_with('"say ""hi"", ok"'))]
        records = parse_frames(frames)
        self.assertEqual(records[0].fields[ROLE.header.index(TEXT_COLUMN)], 'say "hi", ok')

    def test_crlf_lf_and_missing_final_terminator_agree(self):
        tokens = support.row_tokens(ROLE)
        results = []
        for terminator in (b"\n", b"\r\n"):
            results.append([r.fields for r in parse_frames(
                [header_frame(ROLE, terminator), data_frame(ROLE, tokens, terminator)])])
        results.append([r.fields for r in parse_frames(
            [header_frame(ROLE), data_frame(ROLE, tokens).rstrip(b"\n")])])
        self.assertEqual(results[0], results[1])
        self.assertEqual(results[0], results[2])

    def test_quote_state_survives_every_chunk_boundary(self):
        frames = [header_frame(), data_frame(ROLE, self.token_with('"a,b"'))]
        raw = b"".join(frames)
        index = ROLE.header.index(TEXT_COLUMN)
        for chunk in sorted({1, 2, 3, 7, 13, 64, len(raw) - 1, len(raw),
                             csv_reader.CHUNK_BYTES}):
            with self.subTest(chunk=chunk):
                records = parse_frames(frames, chunk=chunk)
                self.assertEqual(len(records), 1)
                self.assertEqual(records[0].fields[index], "a,b")

    def test_multibyte_utf8_split_across_chunks(self):
        frames = [header_frame(), data_frame(ROLE, self.token_with('"é–»x"'))]
        index = ROLE.header.index(TEXT_COLUMN)
        for chunk in (1, 2, 5):
            with self.subTest(chunk=chunk):
                self.assertEqual(parse_frames(frames, chunk=chunk)[0].fields[index], "é–»x")

    def test_a_bom_is_not_silently_stripped(self):
        frame = b"\xef\xbb\xbf" + header_frame()
        with self.assertRaises(csv_reader.ParseFailure) as caught:
            parse_frames([frame])
        self.assertEqual(caught.exception.reason, "HEADER_MISMATCH position=0")


class StructuralFailureTest(unittest.TestCase):
    def test_unterminated_quote_fails(self):
        with self.assertRaises(csv_reader.ParseFailure) as caught:
            parse_frames([header_frame(), b'"unclosed,rest'])
        self.assertEqual(caught.exception.reason, "UNTERMINATED_QUOTE")

    def test_invalid_utf8_fails_without_echoing_bytes(self):
        with self.assertRaises(csv_reader.ParseFailure) as caught:
            parse_frames([header_frame(), b"\xff\xfe,1,2\n"])
        self.assertEqual(caught.exception.reason, "INVALID_UTF8")
        self.assertNotIn("\xff", str(caught.exception))

    def test_wrong_width_row_fails(self):
        short = list(support.row_tokens(ROLE))[:-1]
        with self.assertRaises(csv_reader.ParseFailure) as caught:
            parse_frames([header_frame(), data_frame(ROLE, short)])
        self.assertTrue(caught.exception.reason.startswith("WIDTH_MISMATCH"))
        self.assertEqual(caught.exception.ordinal, 1)

    def test_blank_record_fails(self):
        with self.assertRaises(csv_reader.ParseFailure) as caught:
            parse_frames([header_frame(), b"\n"])
        self.assertEqual(caught.exception.reason, "BLANK_RECORD")

    def test_invalid_quoting_fails(self):
        tokens = list(support.row_tokens(ROLE))
        tokens[ROLE.header.index(TEXT_COLUMN)] = 'bad"quote'
        with self.assertRaises(csv_reader.ParseFailure):
            parse_frames([header_frame(), data_frame(ROLE, tokens)])

    def test_later_malformed_row_reports_its_own_ordinal(self):
        frames = ([header_frame()]
                  + [data_frame(ROLE, support.row_tokens(ROLE, i)) for i in (1, 2)]
                  + [b"a\n"])
        emitted = []
        with self.assertRaises(csv_reader.ParseFailure) as caught:
            for record in csv_reader.parse_records(io.BytesIO(b"".join(frames)), ROLE, 7, 11):
                emitted.append(record)
        self.assertEqual(len(emitted), 2)
        self.assertEqual(caught.exception.ordinal, 3)
        self.assertTrue(caught.exception.reason.startswith("WIDTH_MISMATCH"))

    def test_diagnostic_never_echoes_a_raw_token(self):
        secret = "SECRET-BORROWER-TOKEN"
        tokens = list(support.row_tokens(ROLE))
        tokens[0] = secret
        tokens.pop()
        with self.assertRaises(csv_reader.ParseFailure) as caught:
            parse_frames([header_frame(), data_frame(ROLE, tokens)])
        self.assertNotIn(secret, str(caught.exception))

    def test_no_successful_count_is_claimed_after_failure(self):
        frames = [header_frame(), data_frame(ROLE, support.row_tokens(ROLE)), b"bad\n"]
        with self.assertRaises(csv_reader.ParseFailure):
            parse_frames(frames)


class BoundedFrameTest(unittest.TestCase):
    def index(self):
        return ROLE.header.index(TEXT_COLUMN)

    def test_frame_exactly_at_the_bound_is_accepted(self):
        tokens = list(support.row_tokens(ROLE))
        tokens[self.index()] = '""'
        overhead = len(data_frame(ROLE, tokens))
        content = csv_reader.MAX_FRAME_BYTES - overhead
        tokens[self.index()] = '"' + "x" * content + '"'
        frame = data_frame(ROLE, tokens)
        self.assertEqual(len(frame), csv_reader.MAX_FRAME_BYTES)
        records = parse_frames([header_frame(), frame])
        self.assertEqual(len(records[0].fields[self.index()]), content)

    def test_one_byte_over_the_bound_stops(self):
        tokens = list(support.row_tokens(ROLE))
        tokens[self.index()] = '""'
        overhead = len(data_frame(ROLE, tokens))
        tokens[self.index()] = '"' + "x" * (csv_reader.MAX_FRAME_BYTES - overhead + 1) + '"'
        self.assertEqual(len(data_frame(ROLE, tokens)), csv_reader.MAX_FRAME_BYTES + 1)
        with self.assertRaises(csv_reader.ParseFailure) as caught:
            parse_frames([header_frame(), data_frame(ROLE, tokens)])
        self.assertEqual(caught.exception.reason, "FRAME_OVER_LIMIT")

    def test_many_fields_breaching_the_record_bound_stop(self):
        tokens = ["z" * 40000] * len(ROLE.header)
        self.assertGreater(len(",".join(tokens)), csv_reader.MAX_FRAME_BYTES)
        with self.assertRaises(csv_reader.ParseFailure) as caught:
            parse_frames([header_frame(), data_frame(ROLE, tokens)])
        self.assertEqual(caught.exception.reason, "FRAME_OVER_LIMIT")

    def test_a_field_above_the_standard_library_default_decodes(self):
        default = csv.field_size_limit()
        tokens = list(support.row_tokens(ROLE))
        tokens[0] = "q" * (default + 500)
        records = parse_frames([header_frame(), data_frame(ROLE, tokens)])
        self.assertEqual(len(records[0].fields[0]), default + 500)

    def test_field_limit_is_restored_on_success_and_on_failure(self):
        default = csv.field_size_limit()
        tokens = list(support.row_tokens(ROLE))
        tokens[0] = "q" * (default + 500)
        parse_frames([header_frame(), data_frame(ROLE, tokens)])
        self.assertEqual(csv.field_size_limit(), default)
        with self.assertRaises(csv_reader.ParseFailure):
            parse_frames([header_frame(), b"a\n"])
        self.assertEqual(csv.field_size_limit(), default)


class LazyConsumptionTest(unittest.TestCase):
    def test_first_record_needs_only_bounded_lookahead(self):
        frames = ([header_frame()]
                  + [data_frame(ROLE, support.row_tokens(ROLE, i)) for i in range(1, 500)])
        source = support.CountingStream(b"".join(frames))
        first = next(csv_reader.parse_records(source, ROLE, 7, 11))
        self.assertEqual(first.source_row_number, 1)
        self.assertLess(source.bytes_read, len(frames[-1]) * 500)

    def test_no_growing_history_of_emitted_rows_is_retained(self):
        frames = ([header_frame()]
                  + [data_frame(ROLE, support.row_tokens(ROLE, i)) for i in range(1, 50)])
        for index, record in enumerate(
                csv_reader.parse_records(io.BytesIO(b"".join(frames)), ROLE, 7, 11), 1):
            self.assertEqual(record.source_row_number, index)


class ResourceWatchTest(unittest.TestCase):
    def test_sampled_at_record_and_at_elapsed_time_boundaries(self):
        taken = []

        def measurer():
            taken.append(1)
            return 1024

        clock = [0.0]
        watch = csv_reader.ResourceWatch(clock=lambda: clock[0], measurer=measurer)
        watch.observe(1000, 1000)
        self.assertEqual(len(taken), 1)
        watch.observe(1001, 1001)
        self.assertEqual(len(taken), 1)
        clock[0] = 2.0
        watch.observe(1002, 1002)
        self.assertEqual(len(taken), 2)

    def test_warning_threshold_records_a_sanitised_warning(self):
        watch = csv_reader.ResourceWatch(measurer=lambda: csv_reader.WARNING_RSS_BYTES,
                                         records=1, seconds=0.0)
        watch.observe(1, 1)
        self.assertEqual(watch.warnings, [1])
        self.assertEqual(watch.peak_bytes, csv_reader.WARNING_RSS_BYTES)

    def test_ceiling_stops_without_a_truncated_record(self):
        watch = csv_reader.ResourceWatch(measurer=lambda: csv_reader.LIMIT_RSS_BYTES,
                                         records=1, seconds=0.0)
        with self.assertRaises(csv_reader.ParseFailure) as caught:
            watch.observe(1, 42)
        self.assertEqual(caught.exception.reason, "RSS_BREACH")
        self.assertEqual(caught.exception.ordinal, 42)

    def test_thresholds_are_the_approved_bytes(self):
        self.assertEqual(csv_reader.WARNING_RSS_BYTES, 384 * 1024 * 1024)
        self.assertEqual(csv_reader.LIMIT_RSS_BYTES, 512 * 1024 * 1024)
        self.assertEqual(csv_reader.MAX_FRAME_BYTES, 1024 * 1024)

    def test_breach_during_a_parse_stops_consumption(self):
        frames = ([header_frame()]
                  + [data_frame(ROLE, support.row_tokens(ROLE, i)) for i in range(1, 21)])
        watch = csv_reader.ResourceWatch(measurer=lambda: csv_reader.LIMIT_RSS_BYTES,
                                         records=1, seconds=0.0)
        emitted = []
        with self.assertRaises(csv_reader.ParseFailure):
            for record in csv_reader.parse_records(io.BytesIO(b"".join(frames)), ROLE, 7, 11,
                                                   watch=watch):
                emitted.append(record)
        self.assertEqual(emitted, [])


if __name__ == "__main__":
    unittest.main()
