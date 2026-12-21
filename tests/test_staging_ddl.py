"""Staging DDL tests: the committed file must match its generator and the contracts.

The migration is generated from ``source_contracts.py``, so a schema drift and a contract
drift are the same failure -- which is the point.
"""

from __future__ import annotations

import sys
import importlib.util
import os
import re
import unittest

from home_credit_analytics import source_contracts as sc

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GENERATOR = os.path.join(ROOT, "tools", "generate_staging_ddl.py")
MIGRATION = os.path.join(ROOT, "db", "migrations", "0002b_staging_tables.sql")


def load_generator():
    spec = importlib.util.spec_from_file_location("generate_staging_ddl", GENERATOR)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


GEN = load_generator()
TEXT = open(MIGRATION).read()


def table_block(name):
    match = re.search(r"CREATE TABLE IF NOT EXISTS %s \((.*?)\n\);" % re.escape(name),
                      TEXT, re.S)
    assert match, name
    return match.group(1)


COLUMN_LINE = re.compile(r"^\s{4}([a-z][a-z0-9_]*)\s+"
                         r"(BIGINT|INTEGER|SMALLINT|NUMERIC|TEXT)(\s+NOT NULL)?,?\s*$")


def columns(block):
    """{column: (type, not_null)} for the definition lines only."""
    parsed = {}
    for line in block.splitlines():
        match = COLUMN_LINE.match(line)
        if match:
            parsed[match.group(1)] = (match.group(2), match.group(3) is not None)
    return parsed


class DriftTest(unittest.TestCase):
    def test_committed_file_matches_its_generator(self):
        self.assertEqual(TEXT, GEN.generate())

    def test_check_mode_reports_no_drift(self):
        import subprocess
        result = subprocess.run([sys.executable, GENERATOR, "--check"],
                                capture_output=True, text=True,
                                env={"PYTHONPATH": os.path.join(ROOT, "src"), "PATH": "/usr/bin:/bin"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("matches the source contracts", result.stdout)


class StructureTest(unittest.TestCase):
    def test_three_staging_tables_for_four_sources(self):
        self.assertEqual(GEN.TABLES, ("stg.application", "stg.previous_application",
                                      "stg.bureau"))
        self.assertEqual(len(re.findall(r"CREATE TABLE IF NOT EXISTS", TEXT)), 3)

    def test_application_table_serves_both_cohorts(self):
        self.assertEqual(GEN.TABLE_ROLES["stg.application"],
                         (sc.APPLICATION_TRAIN, sc.APPLICATION_TEST))
        block = table_block("stg.application")
        self.assertIn("\n    target", block)
        self.assertIn("\n    cohort", block)

    def test_every_source_column_is_present_with_its_approved_type(self):
        for table, role in (("stg.application", sc.APPLICATION_TRAIN),
                            ("stg.previous_application", sc.PREVIOUS_APPLICATION),
                            ("stg.bureau", sc.BUREAU)):
            parsed = columns(table_block(table))
            for column in role.header:
                target = column.lower()
                if target == "target" and table != "stg.application":
                    continue
                self.assertIn(target, parsed, (table, column))
                self.assertEqual(parsed[target][0], role.sql_type(column), (table, column))

    def test_column_counts(self):
        self.assertEqual(len(columns(table_block("stg.application"))), 126)
        self.assertEqual(len(columns(table_block("stg.previous_application"))), 40)
        self.assertEqual(len(columns(table_block("stg.bureau"))), 20)

    def test_numeric_is_unconstrained_everywhere(self):
        self.assertNotIn("NUMERIC(", TEXT)
        self.assertIn("NUMERIC stays unconstrained on purpose", TEXT)

    def test_keys_are_not_null_and_attributes_are_not(self):
        parsed = columns(table_block("stg.bureau"))
        self.assertEqual(parsed["sk_id_bureau"], ("BIGINT", True))
        self.assertEqual(parsed["sk_id_curr"], ("BIGINT", False))
        self.assertEqual(parsed["amt_credit_sum_debt"], ("NUMERIC", False))
        self.assertEqual(parsed["source_row_number"], ("BIGINT", True))
        application = columns(table_block("stg.application"))
        self.assertEqual(application["sk_id_curr"], ("BIGINT", True))
        self.assertEqual(application["cohort"], ("TEXT", True))
        self.assertEqual(application["target"], ("SMALLINT", False))

    def test_primary_keys_are_run_scoped_grain(self):
        self.assertIn("application_pkey PRIMARY KEY (load_run_id, sk_id_curr)", TEXT)
        self.assertIn("previous_application_pkey PRIMARY KEY (load_run_id, sk_id_prev)", TEXT)
        self.assertIn("bureau_pkey PRIMARY KEY (load_run_id, sk_id_bureau)", TEXT)

    def test_lineage_is_unique_per_source_row(self):
        for name in ("application", "previous_application", "bureau"):
            self.assertIn("%s_lineage UNIQUE (source_file_id, source_row_number)" % name, TEXT)

    def test_target_domain_check_encodes_the_cohort_rule(self):
        self.assertIn("(cohort = 'train' AND target IS NOT NULL AND target IN (0, 1))", TEXT)
        self.assertIn("(cohort = 'test' AND target IS NULL)", TEXT)

    def test_a_missing_training_label_cannot_slip_through_as_unknown(self):
        # A CHECK only fails on FALSE. 'target IN (0, 1)' alone reads unknown for a NULL
        # training label, and the old text let exactly such a row load.
        clause = TEXT.split("application_target_domain CHECK (")[1].split("\n);")[0]
        self.assertIn("target IS NOT NULL", clause)

    def test_children_reference_the_application_parent_grain(self):
        self.assertIn("FOREIGN KEY (load_run_id, sk_id_curr)\n"
                      "        REFERENCES stg.application (load_run_id, sk_id_curr)", TEXT)

    def test_no_cleaning_or_default_rule_is_encoded_in_ddl(self):
        self.assertNotIn("DEFAULT", TEXT)
        checks = re.findall(r"CHECK \(([^)]*)\)", TEXT)
        for clause in checks:
            self.assertTrue("cohort" in clause or "target" in clause, clause)


class OwnershipAndGrantTest(unittest.TestCase):
    def test_ddl_runs_as_the_owner_and_ends_with_the_gate(self):
        self.assertIn("SET ROLE homecredit_owner;", TEXT)
        self.assertIn("ownership gate: migration must run under SET ROLE homecredit_owner",
                      TEXT)
        self.assertTrue(TEXT.strip().endswith("COMMIT;"))

    def test_loader_receives_insert_only(self):
        grants = re.findall(r"GRANT (\w+) ON (stg\.\w+) TO homecredit_loader;", TEXT)
        self.assertEqual(set(privilege for privilege, _ in grants), {"INSERT"})
        self.assertEqual(sorted(table for _, table in grants),
                         sorted(GEN.TABLES))

    def test_gate_rejects_a_non_insert_loader_grant(self):
        self.assertIn("homecredit_loader holds a non-INSERT stg grant", TEXT)
        self.assertIn("privilege_type IN ('UPDATE','DELETE','TRUNCATE','CREATE','REFERENCES')",
                      TEXT)

    def test_gate_checks_ownership_and_permanence(self):
        self.assertIn("c.relowner", TEXT)
        self.assertIn("relpersistence <> 'p'", TEXT)


if __name__ == "__main__":
    unittest.main()
