-- 0001c_grants_and_defaults.sql -- database foundation, Part C
-- Run as the bootstrap account homecredit_app (superuser may declare defaults FOR ROLE any role).
-- Contains no credential. OpenSpec change: database-foundation, task group 6.
-- One transaction: GRANT and ALTER DEFAULT PRIVILEGES are transactional, so a
-- mid-file failure cannot leave one USAGE grant or one default-privilege entry
-- applied while the rest are missing.

BEGIN;

-- USAGE never follows from schema ownership; it is always explicit.
GRANT USAGE ON SCHEMA stg   TO homecredit_loader;
GRANT USAGE ON SCHEMA audit TO homecredit_loader, homecredit_auditor;

-- Reads bind to the creating role, homecredit_owner. Writes deliberately do NOT appear here:
-- ON TABLES also covers views, so a blanket INSERT default would make a future auto-updatable
-- audit view writable. Each write privilege is granted by the migration that creates its table.
ALTER DEFAULT PRIVILEGES FOR ROLE homecredit_owner IN SCHEMA stg
  GRANT SELECT ON TABLES TO homecredit_loader;

ALTER DEFAULT PRIVILEGES FOR ROLE homecredit_owner IN SCHEMA audit
  GRANT SELECT ON TABLES TO homecredit_loader, homecredit_auditor;

COMMIT;
