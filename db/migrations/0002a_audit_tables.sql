-- 0002a_audit_tables.sql -- audit run/file identity, the event ledger, and the functions
-- that enforce the approved audit-event budget.
--
-- OpenSpec change: application-source-ingestion.
-- Budget authority: docs/IMPLEMENTATION_ROADMAP.md, section
-- "Approved audit event budget schedule": 16 ordinary / 5 protected with 2 recovery
-- cycles for a complete attempt, 8 / 3 with 1 cycle for a rehearsal, 1 / 2 with 0 cycles
-- for a control action, 950 ordinary and 50 protected (46 data + 4 lifecycle) per run,
-- 1,000 events per run, 16 KiB envelope per event.
--
-- Run as homecredit_app. The DDL is executed under SET ROLE homecredit_owner so every
-- relation and function here is owned by homecredit_owner, and the ownership gate at the
-- bottom of this file refuses the whole transaction otherwise.

BEGIN;

SET ROLE homecredit_owner;

CREATE TABLE IF NOT EXISTS audit.load_run (
    load_run_id               BIGSERIAL   NOT NULL,
    dataset_label             TEXT        NOT NULL,
    source_manifest_sha256    TEXT,
    transform_version         TEXT,
    load_status               TEXT        NOT NULL
        CHECK (load_status IN ('pending','loading','validated','active','failed','retired')),
    started_at                TIMESTAMPTZ,
    finished_at               TIMESTAMPTZ,
    active_for_reporting      BOOLEAN     NOT NULL DEFAULT false,
    notes                     TEXT,
    -- Lifetime pools for this run. These are the approved schedule values.
    ordinary_limit            INTEGER     NOT NULL DEFAULT 950,
    protected_data_limit      INTEGER     NOT NULL DEFAULT 46,
    protected_lifecycle_limit INTEGER     NOT NULL DEFAULT 4,
    total_event_limit         INTEGER     NOT NULL DEFAULT 1000,
    ordinary_committed        INTEGER     NOT NULL DEFAULT 0,
    protected_committed       INTEGER     NOT NULL DEFAULT 0,
    lifecycle_committed       INTEGER     NOT NULL DEFAULT 0,
    event_count               INTEGER     NOT NULL DEFAULT 0,
    CONSTRAINT load_run_pkey PRIMARY KEY (load_run_id),
    CONSTRAINT load_run_pools_nonnegative CHECK (
        ordinary_committed >= 0 AND protected_committed >= 0 AND lifecycle_committed >= 0),
    CONSTRAINT load_run_pools_within_limits CHECK (
        ordinary_committed <= ordinary_limit
        AND protected_committed <= protected_data_limit
        AND lifecycle_committed <= protected_lifecycle_limit)
);

CREATE TABLE IF NOT EXISTS audit.source_file (
    source_file_id        BIGSERIAL   NOT NULL,
    load_run_id           BIGINT      NOT NULL REFERENCES audit.load_run (load_run_id),
    file_name             TEXT        NOT NULL,
    source_role           TEXT        NOT NULL,
    included_in_release   BOOLEAN     NOT NULL DEFAULT true,
    source_path_reference TEXT,
    source_sha256         TEXT,
    file_bytes            BIGINT,
    observed_record_count BIGINT,
    count_method          TEXT,
    logical_row_count     BIGINT,
    accepted_row_count    BIGINT,
    rejected_row_count    BIGINT      NOT NULL DEFAULT 0,
    excluded_row_count    BIGINT      NOT NULL DEFAULT 0,
    flagged_row_count     BIGINT      NOT NULL DEFAULT 0,
    validation_state      TEXT        NOT NULL
        CHECK (validation_state IN ('registered','loading','loaded','failed','uncertain')),
    encoding              TEXT,
    archive_reference     TEXT,
    validation_notes      TEXT,
    CONSTRAINT source_file_pkey PRIMARY KEY (source_file_id),
    -- The staging tables reference this pair, so it must be unique on its own.
    CONSTRAINT source_file_run_identity UNIQUE (load_run_id, source_file_id),
    -- One registration per role per run: an identical redelivery is reconciled against
    -- this row, never silently re-registered, and different content for the same role is
    -- a conflict the loader refuses.
    CONSTRAINT source_file_one_role_per_run UNIQUE (load_run_id, source_role)
);

-- Reservations are not stored. What an open admission has not yet committed is its
-- reserved capacity, so a terminal event simply moves the row out of 'open' and the
-- unused slots return to the pool with no separate release bookkeeping to get wrong.
CREATE TABLE IF NOT EXISTS audit.admission (
    attempt_id             UUID        NOT NULL,
    load_run_id            BIGINT      NOT NULL REFERENCES audit.load_run (load_run_id),
    purpose                TEXT        NOT NULL
        CHECK (purpose IN ('complete','rehearsal','resolution_control','lifecycle_control')),
    budget_class           TEXT        NOT NULL
        CHECK (budget_class IN ('protected','lifecycle_protected')),
    -- Which earlier attempt this control resolves. The roadmap requires the reference to
    -- be typed; a control closes its own admission, never another identity's.
    resolves_attempt_id    UUID        REFERENCES audit.admission (attempt_id),
    ordinary_limit         INTEGER     NOT NULL,
    protected_limit        INTEGER     NOT NULL,
    cycle_allowance        INTEGER     NOT NULL,
    ordinary_committed     INTEGER     NOT NULL DEFAULT 0,
    protected_committed    INTEGER     NOT NULL DEFAULT 0,
    recovery_cycles_used   INTEGER     NOT NULL DEFAULT 0,
    status                 TEXT        NOT NULL
        CHECK (status IN ('open','closed','uncertain','resolved')),
    admitted_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    closed_at              TIMESTAMPTZ,
    CONSTRAINT admission_pkey PRIMARY KEY (attempt_id),
    CONSTRAINT admission_schedule CHECK (
        (purpose = 'complete'
            AND ordinary_limit = 16 AND protected_limit = 5 AND cycle_allowance = 2
            AND budget_class = 'protected')
        OR (purpose = 'rehearsal'
            AND ordinary_limit = 8 AND protected_limit = 3 AND cycle_allowance = 1
            AND budget_class = 'protected')
        OR (purpose = 'resolution_control'
            AND ordinary_limit = 1 AND protected_limit = 2 AND cycle_allowance = 0
            AND budget_class = 'protected')
        OR (purpose = 'lifecycle_control'
            AND ordinary_limit = 1 AND protected_limit = 2 AND cycle_allowance = 0
            AND budget_class = 'lifecycle_protected')),
    CONSTRAINT admission_charges_within_limits CHECK (
        ordinary_committed <= ordinary_limit AND protected_committed <= protected_limit),
    -- Only a control names a referenced attempt, and every control must name one.
    CONSTRAINT admission_control_reference CHECK (
        (purpose IN ('resolution_control','lifecycle_control')) = (resolves_attempt_id IS NOT NULL))
);

CREATE INDEX IF NOT EXISTS admission_run_status_idx ON audit.admission (load_run_id, status);

CREATE TABLE IF NOT EXISTS audit.load_event (
    event_id              UUID          NOT NULL,
    load_run_id           BIGINT        NOT NULL REFERENCES audit.load_run (load_run_id),
    attempt_id            UUID          NOT NULL REFERENCES audit.admission (attempt_id),
    event_sequence        BIGINT        NOT NULL,
    event_type            TEXT          NOT NULL,
    budget_class          TEXT          NOT NULL
        CHECK (budget_class IN ('ordinary','protected','lifecycle_protected')),
    source_file_id        BIGINT        REFERENCES audit.source_file (source_file_id),
    observed_at           TIMESTAMPTZ   NOT NULL DEFAULT now(),
    recorded_at           TIMESTAMPTZ   NOT NULL DEFAULT now(),
    cycle_no              INTEGER,
    resolves_attempt_id   UUID,
    outcome               TEXT,
    reason                TEXT,
    details               JSONB         NOT NULL DEFAULT '{}'::jsonb,
    details_bytes         INTEGER       NOT NULL,
    CONSTRAINT load_event_pkey PRIMARY KEY (event_id),
    CONSTRAINT load_event_run_sequence UNIQUE (load_run_id, event_sequence),
    -- The 16 KiB envelope bounds this row's own recorded payload. It is NOT a claim about
    -- WAL, index or TOAST growth; that physical cost is still unmeasured.
    CONSTRAINT load_event_details_within_envelope CHECK (details_bytes <= 16384),
    -- Exactly the approved taxonomy. Nothing else may be recorded.
    CONSTRAINT load_event_type_known CHECK (
        event_type IN ('attempt_admitted','file_started','file_completed',
                       'reconciliation_recorded','validation_recorded','attempt_failed',
                       'recovery_detected','recovery_unresolved','attempt_uncertain',
                       'attempt_closed','recovery_resolved_closure',
                       'recovery_unresolved_uncertain','control_decision','control_uncertain')),
    CONSTRAINT load_event_class_matches_type CHECK (
        (event_type IN ('attempt_admitted','file_started','file_completed',
                        'reconciliation_recorded','validation_recorded')
            AND budget_class = 'ordinary')
        OR (event_type IN ('attempt_failed','recovery_detected','recovery_unresolved',
                           'attempt_uncertain','attempt_closed','recovery_resolved_closure',
                           'recovery_unresolved_uncertain','control_decision',
                           'control_uncertain')
            AND budget_class IN ('protected','lifecycle_protected'))),
    -- File evidence belongs to an attempt that is working on a file.
    CONSTRAINT load_event_file_evidence_has_file CHECK (
        event_type NOT IN ('file_started','file_completed') OR source_file_id IS NOT NULL)
);

CREATE INDEX IF NOT EXISTS load_event_attempt_idx ON audit.load_event (attempt_id, event_type);
CREATE INDEX IF NOT EXISTS load_event_file_idx ON audit.load_event (source_file_id, event_type);

-- The file-restart rule as a real constraint: within one attempt a required file emits
-- file_started once and can complete once. A recovery cycle re-processing an incomplete
-- file is recorded by that cycle's recovery_detected, never by a second start, which is
-- what keeps the ordinary worst case at 11 of 16 instead of 19.
CREATE UNIQUE INDEX IF NOT EXISTS one_start_per_file_per_attempt
    ON audit.load_event (attempt_id, source_file_id)
    WHERE event_type = 'file_started';
CREATE UNIQUE INDEX IF NOT EXISTS one_completion_per_file_per_attempt
    ON audit.load_event (attempt_id, source_file_id)
    WHERE event_type = 'file_completed';

-- --------------------------------------------------------------- admission

CREATE OR REPLACE FUNCTION audit.admit(
    p_run_id bigint,
    p_attempt_id uuid,
    p_purpose text,
    p_resolves_attempt_id uuid DEFAULT NULL
) RETURNS void AS $$
DECLARE
    v_run            audit.load_run%ROWTYPE;
    v_ordinary       integer;
    v_protected      integer;
    v_cycles         integer;
    v_class          text;
    v_held_data      bigint;
    v_held_life      bigint;
    v_held_ordinary  bigint;
BEGIN
    SELECT * INTO STRICT v_run FROM audit.load_run WHERE load_run_id = p_run_id FOR UPDATE;

    IF v_run.load_status IN ('retired','active','failed') THEN
        RAISE EXCEPTION 'ADMIT_REFUSED_RUN_STATUS';
    END IF;

    -- An unresolved attempt blocks fresh data or rehearsal admission on that run. This is
    -- a status rule, not a capacity hold, and only a committed control resolution lifts it.
    IF p_purpose IN ('complete','rehearsal')
       AND EXISTS (SELECT 1 FROM audit.admission
                    WHERE load_run_id = p_run_id AND status = 'uncertain') THEN
        RAISE EXCEPTION 'STATUS_BLOCK_UNRESOLVED_ATTEMPT';
    END IF;

    IF p_purpose = 'complete'            THEN v_ordinary := 16; v_protected := 5; v_cycles := 2; v_class := 'protected';
    ELSIF p_purpose = 'rehearsal'        THEN v_ordinary :=  8; v_protected := 3; v_cycles := 1; v_class := 'protected';
    ELSIF p_purpose = 'resolution_control' THEN v_ordinary := 1; v_protected := 2; v_cycles := 0; v_class := 'protected';
    ELSIF p_purpose = 'lifecycle_control'  THEN v_ordinary := 1; v_protected := 2; v_cycles := 0; v_class := 'lifecycle_protected';
    ELSE RAISE EXCEPTION 'ADMIT_REFUSED_UNKNOWN_PURPOSE';
    END IF;

    IF p_purpose IN ('resolution_control','lifecycle_control') THEN
        IF p_resolves_attempt_id IS NULL THEN
            RAISE EXCEPTION 'ADMIT_REFUSED_MISSING_REFERENCE';
        END IF;
    ELSIF p_resolves_attempt_id IS NOT NULL THEN
        RAISE EXCEPTION 'ADMIT_REFUSED_UNEXPECTED_REFERENCE';
    END IF;

    -- Reserved-but-uncommitted capacity across the run, by pool.
    SELECT coalesce(sum(ordinary_limit - ordinary_committed), 0),
           coalesce(sum(CASE WHEN budget_class = 'protected'
                             THEN protected_limit - protected_committed END), 0),
           coalesce(sum(CASE WHEN budget_class = 'lifecycle_protected'
                             THEN protected_limit - protected_committed END), 0)
      INTO v_held_ordinary, v_held_data, v_held_life
      FROM audit.admission
     WHERE load_run_id = p_run_id AND status = 'open';

    IF v_run.ordinary_committed + v_held_ordinary + v_ordinary > v_run.ordinary_limit THEN
        RAISE EXCEPTION 'ADMIT_REFUSED_ORDINARY';
    END IF;
    IF v_class = 'protected' AND
       v_run.protected_committed + v_held_data + v_protected > v_run.protected_data_limit THEN
        RAISE EXCEPTION 'ADMIT_REFUSED_PROTECTED';
    END IF;
    IF v_class = 'lifecycle_protected' AND
       v_run.lifecycle_committed + v_held_life + v_protected > v_run.protected_lifecycle_limit THEN
        RAISE EXCEPTION 'ADMIT_REFUSED_LIFECYCLE';
    END IF;
    IF v_run.event_count + 1 + v_ordinary + v_protected > v_run.total_event_limit THEN
        RAISE EXCEPTION 'ADMIT_REFUSED_EVENT_TOTAL';
    END IF;

    INSERT INTO audit.admission (attempt_id, load_run_id, purpose, budget_class,
                                 resolves_attempt_id, ordinary_limit, protected_limit,
                                 cycle_allowance, status)
    VALUES (p_attempt_id, p_run_id, p_purpose, v_class, p_resolves_attempt_id,
            v_ordinary, v_protected, v_cycles, 'open');

    PERFORM audit.record_event(p_run_id => p_run_id, p_attempt_id => p_attempt_id,
                               p_event_id => gen_random_uuid(),
                               p_event_type => 'attempt_admitted',
                               p_details => jsonb_build_object(
                                   'purpose', p_purpose,
                                   'ordinary_limit', v_ordinary,
                                   'protected_limit', v_protected,
                                   'cycle_allowance', v_cycles));
END
$$ LANGUAGE plpgsql;

-- --------------------------------------------------------------- event write

CREATE OR REPLACE FUNCTION audit.record_event(
    p_run_id bigint,
    p_attempt_id uuid,
    p_event_id uuid,
    p_event_type text,
    p_source_file_id bigint DEFAULT NULL,
    p_cycle_no integer DEFAULT NULL,
    p_outcome text DEFAULT NULL,
    p_reason text DEFAULT NULL,
    p_details jsonb DEFAULT '{}'::jsonb,
    p_resolves_attempt_id uuid DEFAULT NULL
) RETURNS text AS $$
DECLARE
    v_run  audit.load_run%ROWTYPE;
    v_att  audit.admission%ROWTYPE;
    v_prior audit.load_event%ROWTYPE;
    v_new  audit.load_event%ROWTYPE;
    v_class text;
    v_ordinary boolean;
    v_committed bigint;
    v_terminal boolean;
BEGIN
    SELECT * INTO STRICT v_run FROM audit.load_run WHERE load_run_id = p_run_id FOR UPDATE;
    SELECT * INTO STRICT v_att FROM audit.admission
      WHERE attempt_id = p_attempt_id AND load_run_id = p_run_id FOR UPDATE;

    v_ordinary := p_event_type IN ('attempt_admitted','file_started','file_completed',
                                   'reconciliation_recorded','validation_recorded');
    v_class := CASE WHEN v_ordinary THEN 'ordinary' ELSE v_att.budget_class END;
    v_terminal := p_event_type IN ('attempt_closed','recovery_resolved_closure',
                                   'recovery_unresolved_uncertain','attempt_uncertain',
                                   'control_decision','control_uncertain');

    -- Exact event id plus exact content is a redelivery: it costs nothing and consumes no
    -- slot, and it is honoured even after the attempt reached terminal.
    SELECT * INTO v_prior FROM audit.load_event WHERE event_id = p_event_id;
    IF FOUND THEN
        IF v_prior.attempt_id = p_attempt_id
           AND v_prior.event_type = p_event_type
           AND coalesce(v_prior.cycle_no, -1) = coalesce(p_cycle_no, -1)
           AND coalesce(v_prior.source_file_id, 0) = coalesce(p_source_file_id, 0)
           AND coalesce(v_prior.outcome, '') = coalesce(p_outcome, '')
           AND coalesce(v_prior.reason, '') = coalesce(p_reason, '')
           AND v_prior.details = p_details THEN
            RETURN 'REDELIVERED_FREE';
        END IF;
        -- Same id, different content: an integrity failure, not a retry.
        RAISE EXCEPTION 'INTEGRITY_FAILURE';
    END IF;

    -- A terminal event closes the identity for capacity purposes. Nothing further may be
    -- recorded for it, which is why a post-uncertainty resolution must be the control's own
    -- event rather than a late event on the old attempt.
    IF v_att.status <> 'open' THEN
        RAISE EXCEPTION 'TERMINAL_ALREADY_RECORDED';
    END IF;

    IF v_ordinary THEN
        IF v_att.ordinary_committed + 1 > v_att.ordinary_limit THEN
            RAISE EXCEPTION 'NO_ORDINARY_SLOT';
        END IF;
        IF v_run.ordinary_committed + 1 > v_run.ordinary_limit THEN
            RAISE EXCEPTION 'ADMIT_REFUSED_ORDINARY';
        END IF;
    ELSE
        IF v_att.protected_committed + 1 > v_att.protected_limit THEN
            RAISE EXCEPTION 'NO_PROTECTED_SLOT';
        END IF;
        IF v_att.budget_class = 'protected' THEN
            IF v_run.protected_committed + 1 > v_run.protected_data_limit THEN
                RAISE EXCEPTION 'PROTECTED_POOL_EXHAUSTED';
            END IF;
        ELSE
            IF v_run.lifecycle_committed + 1 > v_run.protected_lifecycle_limit THEN
                RAISE EXCEPTION 'LIFECYCLE_POOL_EXHAUSTED';
            END IF;
        END IF;
    END IF;

    -- Recovery-cycle counting. A cycle counts as entered only when its detection commits,
    -- which this row-level increment inside the caller's transaction gives for free: a
    -- rollback undoes it. Once the allowance is spent only U remains legal.
    IF p_event_type = 'recovery_detected' THEN
        IF v_att.recovery_cycles_used >= v_att.cycle_allowance THEN
            RAISE EXCEPTION 'CYCLE_ALLOWANCE_EXHAUSTED';
        END IF;
    END IF;

    -- E-i exists only while another cycle is still permitted. On the final cycle an
    -- unresolved observation must be EU: a bare E would spend the last protected slot on a
    -- non-terminal event and leave the identity unable to pay for its own terminal release.
    IF p_event_type = 'recovery_unresolved' THEN
        IF p_cycle_no IS NULL THEN
            RAISE EXCEPTION 'CYCLE_REQUIRED';
        END IF;
        IF p_cycle_no >= v_att.cycle_allowance THEN
            RAISE EXCEPTION 'FORBIDDEN_COMBINATION_FINAL_CYCLE_REQUIRES_EU_NOT_BARE_E';
        END IF;
    END IF;

    -- Outcome-plus-closure folding: EC and EU are one observation at one moment, so they
    -- may only be used when nothing has already committed for that cycle, and EU only at
    -- the final cycle.
    IF p_event_type IN ('recovery_resolved_closure','recovery_unresolved_uncertain') THEN
        IF p_cycle_no IS NULL THEN
            RAISE EXCEPTION 'CYCLE_REQUIRED';
        END IF;
        SELECT count(*) INTO v_committed FROM audit.load_event
         WHERE attempt_id = p_attempt_id AND event_type = 'recovery_unresolved'
           AND cycle_no = p_cycle_no;
        IF v_committed > 0 THEN
            RAISE EXCEPTION 'FORBIDDEN_COMBINATION_OUTCOME_ALREADY_COMMITTED';
        END IF;
        IF p_event_type = 'recovery_unresolved_uncertain'
           AND p_cycle_no <> v_att.cycle_allowance THEN
            RAISE EXCEPTION 'FORBIDDEN_COMBINATION_NONFINAL_CYCLE_MUST_RECORD_OUTCOME';
        END IF;
    END IF;

    -- Controls carry their reference from the admission, and only a control may carry one.
    IF p_event_type IN ('control_decision','control_uncertain') THEN
        IF v_att.purpose NOT IN ('resolution_control','lifecycle_control') THEN
            RAISE EXCEPTION 'FORBIDDEN_COMBINATION_CONTROL_EVENT_ON_ATTEMPT';
        END IF;
        IF p_resolves_attempt_id IS NULL THEN
            p_resolves_attempt_id := v_att.resolves_attempt_id;
        END IF;
    ELSIF v_att.purpose IN ('resolution_control','lifecycle_control')
          AND p_event_type NOT IN ('attempt_admitted','control_decision','control_uncertain') THEN
        RAISE EXCEPTION 'FORBIDDEN_COMBINATION_ATTEMPT_EVENT_ON_CONTROL';
    END IF;

    v_new.event_id := p_event_id;
    v_new.load_run_id := p_run_id;
    v_new.attempt_id := p_attempt_id;
    v_new.event_sequence := v_run.event_count + 1;
    v_new.event_type := p_event_type;
    v_new.budget_class := v_class;
    v_new.source_file_id := p_source_file_id;
    v_new.cycle_no := p_cycle_no;
    v_new.resolves_attempt_id := p_resolves_attempt_id;
    v_new.outcome := p_outcome;
    v_new.reason := p_reason;
    v_new.details := p_details;
    v_new.details_bytes := octet_length(p_details::text);
    v_new.observed_at := now();
    v_new.recorded_at := now();

    INSERT INTO audit.load_event VALUES (v_new.*);

    IF v_ordinary THEN
        UPDATE audit.admission SET ordinary_committed = ordinary_committed + 1
         WHERE attempt_id = p_attempt_id;
        UPDATE audit.load_run SET ordinary_committed = ordinary_committed + 1
         WHERE load_run_id = p_run_id;
    ELSE
        UPDATE audit.admission SET protected_committed = protected_committed + 1
         WHERE attempt_id = p_attempt_id;
        IF v_att.budget_class = 'protected' THEN
            UPDATE audit.load_run SET protected_committed = protected_committed + 1
             WHERE load_run_id = p_run_id;
        ELSE
            UPDATE audit.load_run SET lifecycle_committed = lifecycle_committed + 1
             WHERE load_run_id = p_run_id;
        END IF;
    END IF;
    UPDATE audit.load_run SET event_count = event_count + 1 WHERE load_run_id = p_run_id;
    IF p_event_type = 'recovery_detected' THEN
        UPDATE audit.admission SET recovery_cycles_used = recovery_cycles_used + 1
         WHERE attempt_id = p_attempt_id;
    END IF;

    -- Terminal release. Roadmap line: a reservation is released only by that identity's own
    -- committed terminal event, which carries the outcome and the released amounts
    -- atomically. Leaving 'open' returns the unused slots to the pool because reservations
    -- are derived from open admissions.
    IF v_terminal THEN
        UPDATE audit.admission
           SET status = CASE WHEN p_event_type IN ('attempt_closed','recovery_resolved_closure',
                                                   'control_decision')
                             THEN CASE WHEN v_att.purpose IN ('resolution_control',
                                                              'lifecycle_control')
                                       THEN 'resolved' ELSE 'closed' END
                             ELSE 'uncertain' END,
               closed_at = now()
         WHERE attempt_id = p_attempt_id;

        -- A committed control resolution is what lifts the run's status block.
        IF p_event_type = 'control_decision' AND p_resolves_attempt_id IS NOT NULL THEN
            UPDATE audit.admission SET status = 'resolved'
             WHERE attempt_id = p_resolves_attempt_id AND status = 'uncertain';
        END IF;
    END IF;

    RETURN CASE WHEN v_terminal THEN 'TERMINAL_COMMITTED' ELSE 'COMMITTED' END;
END
$$ LANGUAGE plpgsql;

-- Lost-acknowledgement reconciliation: the loader asks what actually committed instead of
-- reinserting blind. Notes are not recovery evidence, so this reads the ledger only.
CREATE OR REPLACE FUNCTION audit.event_committed(p_event_id uuid)
RETURNS audit.load_event AS $$
    SELECT * FROM audit.load_event WHERE event_id = p_event_id
$$ LANGUAGE sql;

CREATE OR REPLACE FUNCTION audit.attempt_state(p_attempt_id uuid)
RETURNS TABLE (status text, ordinary_committed integer, protected_committed integer,
               recovery_cycles_used integer) AS $$
    SELECT a.status, a.ordinary_committed, a.protected_committed, a.recovery_cycles_used
      FROM audit.admission a WHERE a.attempt_id = p_attempt_id
$$ LANGUAGE sql;

RESET ROLE;

-- --------------------------------------------------------------- privileges
-- Default privileges from 0001c already give homecredit_loader and homecredit_auditor
-- SELECT on every owner-created table in audit, so only writes are granted here, per
-- table. Nothing grants UPDATE or DELETE on the event ledger: it is insert-only for the
-- ordinary writer.

GRANT INSERT ON audit.load_event TO homecredit_loader;
GRANT INSERT, UPDATE ON audit.load_run, audit.source_file, audit.admission TO homecredit_loader;
GRANT USAGE ON SEQUENCE audit.load_run_load_run_id_seq, audit.source_file_source_file_id_seq
    TO homecredit_loader;

-- Functions are created with PUBLIC EXECUTE. That is exactly the blanket privilege this
-- model rejects, so it is removed before the narrow grant is made.
REVOKE ALL ON FUNCTION audit.admit(bigint, uuid, text, uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION audit.record_event(bigint, uuid, uuid, text, bigint, integer, text,
                                          text, jsonb, uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION audit.event_committed(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION audit.attempt_state(uuid) FROM PUBLIC;

GRANT EXECUTE ON FUNCTION audit.admit(bigint, uuid, text, uuid) TO homecredit_loader;
GRANT EXECUTE ON FUNCTION audit.record_event(bigint, uuid, uuid, text, bigint, integer, text,
                                             text, jsonb, uuid) TO homecredit_loader;
GRANT EXECUTE ON FUNCTION audit.event_committed(uuid) TO homecredit_loader, homecredit_auditor;
GRANT EXECUTE ON FUNCTION audit.attempt_state(uuid) TO homecredit_loader, homecredit_auditor;

SET ROLE homecredit_owner;

-- --------------------------------------------------------------- ownership gate
-- Repeated from db/verification/0001_ownership_gate.sql, extended to the functions this
-- migration adds: every object created here must be owned by homecredit_owner, permanent,
-- and not writable by the auditor or creatable by the loader.

DO $$
DECLARE
    row_record record;
    violations text := '';
BEGIN
    IF current_user <> 'homecredit_owner' THEN
        RAISE EXCEPTION 'ownership gate: migration must run under SET ROLE homecredit_owner, current_user = %', current_user;
    END IF;

    FOR row_record IN
        SELECT n.nspname, c.relname, c.relkind, c.relpersistence, a.rolname AS owner
          FROM pg_class c
          JOIN pg_namespace n ON n.oid = c.relnamespace
          JOIN pg_roles a ON a.oid = c.relowner
         WHERE n.nspname IN ('stg','audit')
           AND c.relkind IN ('r','p','f','v','m')
    LOOP
        IF row_record.owner <> 'homecredit_owner' THEN
            violations := violations || format('%s.%s owned by %s; ',
                row_record.nspname, row_record.relname, row_record.owner);
        END IF;
        IF row_record.relpersistence <> 'p' THEN
            violations := violations || format('%s.%s is not a permanent relation (%s); ',
                row_record.nspname, row_record.relname, row_record.relpersistence);
        END IF;
    END LOOP;

    FOR row_record IN
        SELECT p.pronamespace::regnamespace AS nsp, p.proname, a.rolname AS owner
          FROM pg_proc p
          JOIN pg_roles a ON a.oid = p.proowner
         WHERE p.pronamespace = 'audit'::regnamespace
    LOOP
        IF row_record.owner <> 'homecredit_owner' THEN
            violations := violations || format('function %s.%s owned by %s; ',
                row_record.nsp, row_record.proname, row_record.owner);
        END IF;
    END LOOP;

    -- The auditor must not hold any write privilege on any audit object, and the ledger
    -- must not be updatable or deletable by the ordinary writer.
    IF EXISTS (SELECT 1 FROM information_schema.role_table_grants
                WHERE grantee = 'homecredit_auditor'
                  AND table_schema = 'audit'
                  AND privilege_type <> 'SELECT') THEN
        violations := violations || 'homecredit_auditor holds a non-SELECT audit grant; ';
    END IF;
    IF EXISTS (SELECT 1 FROM information_schema.role_table_grants
                WHERE grantee = 'homecredit_loader'
                  AND table_name = 'load_event'
                  AND privilege_type IN ('UPDATE','DELETE','TRUNCATE','REFERENCES')) THEN
        violations := violations || 'audit.load_event is not insert-only for the writer; ';
    END IF;

    IF violations <> '' THEN
        RAISE EXCEPTION 'ownership gate failed: %', rtrim(violations, '; ');
    END IF;
END
$$;

COMMIT;
