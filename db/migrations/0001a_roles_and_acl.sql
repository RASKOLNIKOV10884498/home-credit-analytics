-- 0001a_roles_and_acl.sql -- database foundation, Part A
-- Run as the bootstrap account homecredit_app. Contains no credential.
-- OpenSpec change: database-foundation, task group 4.

BEGIN;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname IN
      ('homecredit_owner','homecredit_migrator','homecredit_loader','homecredit_auditor','homecredit_transform'))
  THEN RAISE EXCEPTION 'foundation role already exists - abort'; END IF;

  IF EXISTS (SELECT 1 FROM pg_namespace WHERE nspname IN ('stg','audit','clean','mart'))
  THEN RAISE EXCEPTION 'foundation schema already exists - abort'; END IF;
END
$$;

CREATE ROLE homecredit_owner    NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE homecredit_migrator LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE homecredit_loader   LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE homecredit_auditor  LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;

-- PostgreSQL 16+ accepts exactly one membership option per statement.
GRANT homecredit_owner TO homecredit_migrator WITH INHERIT FALSE;
GRANT homecredit_owner TO homecredit_migrator WITH SET TRUE;

REVOKE CONNECT, TEMPORARY ON DATABASE homecredit FROM PUBLIC;
GRANT CONNECT ON DATABASE homecredit TO homecredit_migrator, homecredit_loader, homecredit_auditor;
GRANT CREATE  ON DATABASE homecredit TO homecredit_owner;

REVOKE CREATE ON SCHEMA public FROM PUBLIC;
REVOKE USAGE  ON SCHEMA public FROM homecredit_loader, homecredit_auditor;

COMMIT;
