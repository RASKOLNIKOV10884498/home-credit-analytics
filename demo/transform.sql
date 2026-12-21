-- Only the disposable demo uses this local login.
BEGIN;
CREATE ROLE homecredit_transform LOGIN;
GRANT CONNECT ON DATABASE homecredit TO homecredit_transform;
GRANT USAGE ON SCHEMA stg, audit TO homecredit_transform;
GRANT SELECT ON stg.application, stg.previous_application, stg.bureau,
    audit.load_run, audit.source_file, audit.admission TO homecredit_transform;
CREATE SCHEMA clean AUTHORIZATION homecredit_transform;
CREATE SCHEMA mart AUTHORIZATION homecredit_transform;
COMMIT;
