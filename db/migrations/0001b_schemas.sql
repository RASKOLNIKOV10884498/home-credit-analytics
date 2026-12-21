-- 0001b_schemas.sql -- database foundation, Part B
-- Run as homecredit_migrator. Contains no credential.
-- OpenSpec change: database-foundation, task group 5.
-- One transaction: CREATE SCHEMA, SET ROLE and the identity assertions are all
-- transactional in PostgreSQL, so a mid-file failure leaves no half-created schema.
-- With ON_ERROR_STOP=1 an aborted transaction is rolled back when the session ends.

BEGIN;

-- The session identity must remain the migrator; only the assumed identity creates objects.
SELECT session_user, current_user;

SET ROLE homecredit_owner;

-- Fails the batch unless SET ROLE actually took effect.
DO $$
BEGIN
  IF current_user <> 'homecredit_owner' THEN
    RAISE EXCEPTION 'SET ROLE did not take effect: current_user = %', current_user;
  END IF;
END
$$;

-- Plain CREATE SCHEMA: IF NOT EXISTS cannot set or confirm an owner, and ownership by
-- current_user is the point of running this file as the assumed owner.
CREATE SCHEMA stg;
CREATE SCHEMA audit;

RESET ROLE;

SELECT nspname, pg_get_userbyid(nspowner) AS owner
  FROM pg_namespace
 WHERE nspname IN ('stg','audit')
 ORDER BY 1;

COMMIT;
