-- Enterprise Rustification Pipeline — PostgreSQL 16 Schema
-- Full re-run model: each submission creates a new row in migration_runs (no delta merging).

CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- 1. Portfolio & Onboarding Inventory (1 row per onboarded application/repo)
CREATE TABLE applications (
    app_id              TEXT PRIMARY KEY,              -- e.g. 'payments-auth-svc'
    name                TEXT NOT NULL,
    repo_url            TEXT NOT NULL,
    provider_type       TEXT NOT NULL CHECK (provider_type IN ('LOCAL_MOCK', 'GITHUB')),
    owner_team          TEXT NOT NULL,
    wave                TEXT NOT NULL,                 -- e.g. 'wave-1', 'wave-2'
    language            TEXT NOT NULL CHECK (language IN ('JAVA', 'DOTNET', 'OTHER')),
    framework           TEXT,                          -- e.g. 'Spring Boot 3.2', 'ASP.NET Core 8'
    runtime_version     TEXT,                          -- e.g. 'JDK 17', '.NET 8.0'
    loc                 INTEGER,
    dependency_count    INTEGER,
    description         TEXT,                          -- high-level service description
    repo_size_kb        NUMERIC(12, 2),                -- repository size on disk
    file_counts_json    JSONB NOT NULL DEFAULT '{}'::jsonb, -- e.g. {".java": 12, ".xml": 3, ".yml": 2}
    is_reachable        BOOLEAN NOT NULL DEFAULT FALSE,
    freeze_state        TEXT NOT NULL DEFAULT 'UNFROZEN'
                        CHECK (freeze_state IN ('UNFROZEN', 'FROZEN', 'EXCEPTION_ONLY', 'DRIFT_DETECTED')),
    is_read_only        BOOLEAN NOT NULL DEFAULT FALSE,
    latest_remote_sha   TEXT,
    last_checked_at     TIMESTAMPTZ,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 2. Code Freeze & Reachability Audit Log
CREATE TABLE freeze_checks (
    check_id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    app_id              TEXT NOT NULL REFERENCES applications(app_id) ON DELETE CASCADE,
    is_reachable        BOOLEAN NOT NULL,
    is_read_only        BOOLEAN NOT NULL,
    observed_sha        TEXT,
    expected_sha        TEXT,
    drift_detected      BOOLEAN NOT NULL DEFAULT FALSE,
    exception_ticket    TEXT,                          -- zero-day / critical CVE exception ref
    notes               TEXT,
    checked_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 3. Full Migration Runs (1..N attempts per application)
CREATE TABLE migration_runs (
    run_id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    run_code            TEXT UNIQUE,                   -- human-readable DB ID, e.g. 'RUN-0001'
    app_id              TEXT NOT NULL REFERENCES applications(app_id) ON DELETE CASCADE,
    attempt_number      INTEGER NOT NULL,
    trigger_reason      TEXT NOT NULL CHECK (trigger_reason IN ('INITIAL', 'ZERO_DAY_PATCH', 'UPSTREAM_CHANGE', 'RETRY')),
    pre_freeze_tag      TEXT,                          -- e.g. 'v1.2.0'
    source_tag          TEXT NOT NULL,                 -- e.g. 'v1.2.0-freeze' or 'v1.2.0-zdp1'
    target_tag          TEXT,                          -- e.g. 'v1.2.0-rs1'
    source_commit_sha   TEXT NOT NULL,
    conversion_mode     TEXT NOT NULL CHECK (conversion_mode IN ('FIXTURE', 'AGENT', 'AWS_SERVICE')),
    s3_source_uri       TEXT,
    s3_origin_uri       TEXT NOT NULL,
    s3_dest_uri         TEXT,
    execution_arn       TEXT,                          -- Step Functions execution ARN
    conversion_status   TEXT NOT NULL DEFAULT 'PENDING'
                        CHECK (conversion_status IN ('PENDING', 'CONVERTING', 'VALIDATED', 'NOT_VALIDATED', 'FAILED')),
    gate_status         TEXT NOT NULL DEFAULT 'PENDING'
                        CHECK (gate_status IN ('PENDING', 'PASS', 'FAIL', 'NEEDS_REVIEW')),
    overall_stage       TEXT NOT NULL DEFAULT 'INTAKE'
                        CHECK (overall_stage IN ('INTAKE', 'RUSTIFYING', 'VALIDATING', 'STAGING', 'ROLLING_OUT', 'COMPLETED', 'ROLLED_BACK', 'FAILED')),
    triggered_by        TEXT NOT NULL,
    started_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    completed_at        TIMESTAMPTZ,
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (app_id, attempt_number)
);

-- 4. Validation Jobs (updated live by each ephemeral K8s Job / CodeBuild task)
CREATE TABLE validation_jobs (
    job_id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    run_id              UUID NOT NULL REFERENCES migration_runs(run_id) ON DELETE CASCADE,
    job_type            TEXT NOT NULL
                        CHECK (job_type IN ('RUST_ANYTHING_GATE', 'LEAN_ALLIUM', 'UNIT_BDD', 'SECURITY_QUALITY', 'PERF_CONTRACT_DAST', 'STAGING_READINESS')),
    status              TEXT NOT NULL DEFAULT 'QUEUED'
                        CHECK (status IN ('QUEUED', 'RUNNING', 'PASS', 'FAIL', 'ERROR', 'SKIPPED')),
    is_required         BOOLEAN NOT NULL DEFAULT TRUE,
    attempt             INTEGER NOT NULL DEFAULT 1,
    summary_json        JSONB NOT NULL DEFAULT '{}'::jsonb,
    report_s3_uri       TEXT,
    started_at          TIMESTAMPTZ,
    finished_at         TIMESTAMPTZ,
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (run_id, job_type, attempt)
);

-- 5. Build Artifacts & Staging Release Readiness (Go / No-Go)
CREATE TABLE artifacts (
    artifact_id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    run_id              UUID NOT NULL UNIQUE REFERENCES migration_runs(run_id) ON DELETE CASCADE,
    registry_uri        TEXT NOT NULL,
    image_digest        TEXT NOT NULL,
    rust_version        TEXT,
    legacy_image_mb     NUMERIC(10, 2),
    rust_image_mb       NUMERIC(10, 2),
    sbom_s3_uri         TEXT,
    signed              BOOLEAN NOT NULL DEFAULT FALSE,
    staging_status      TEXT NOT NULL DEFAULT 'PENDING'
                        CHECK (staging_status IN ('PENDING', 'DEPLOYED', 'VERIFIED', 'FAILED')),
    readiness_decision  TEXT NOT NULL DEFAULT 'PENDING'
                        CHECK (readiness_decision IN ('PENDING', 'GO', 'NO_GO')),
    approved_by         TEXT,
    approved_at         TIMESTAMPTZ,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 6. Progressive Canary Rollouts (1% -> 10% -> 70% -> 100%)
CREATE TABLE rollouts (
    rollout_id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    run_id              UUID NOT NULL REFERENCES migration_runs(run_id) ON DELETE CASCADE,
    traffic_plane       TEXT NOT NULL CHECK (traffic_plane IN ('TRAEFIK_LOCAL', 'INTERNAL_ALB', 'AKAMAI')),
    legacy_weight       INTEGER NOT NULL DEFAULT 100 CHECK (legacy_weight BETWEEN 0 AND 100),
    rust_weight         INTEGER NOT NULL DEFAULT 0 CHECK (rust_weight BETWEEN 0 AND 100),
    status              TEXT NOT NULL DEFAULT 'SHADOWING'
                        CHECK (status IN ('SHADOWING', 'CANARY', 'PAUSED', 'PROMOTED', 'ROLLED_BACK')),
    error_rate_pct      NUMERIC(6, 3),
    p95_latency_ms      NUMERIC(10, 2),
    legacy_p95_ms       NUMERIC(10, 2),
    parity_diff_pct     NUMERIC(6, 3),
    rollback_reason     TEXT,
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CHECK (legacy_weight + rust_weight = 100)
);

-- 7. Immutable Audit Event Log (for CISO compliance export)
CREATE TABLE audit_events (
    event_id            BIGSERIAL PRIMARY KEY,
    app_id              TEXT REFERENCES applications(app_id) ON DELETE SET NULL,
    run_id              UUID REFERENCES migration_runs(run_id) ON DELETE SET NULL,
    actor               TEXT NOT NULL,
    event_type          TEXT NOT NULL,                 -- e.g. 'FREEZE_VERIFIED', 'RUN_STARTED', 'GATE_PASSED', 'ROLLOUT_WEIGHT_CHANGED', 'AUTO_ROLLBACK'
    payload_json        JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 8. Platform Feature Flags (toggled via Admin Panel -> Audit, Flags & Logs)
CREATE TABLE feature_flags (
    flag_key            TEXT PRIMARY KEY,
    label               TEXT NOT NULL,
    description         TEXT,
    enabled             BOOLEAN NOT NULL DEFAULT FALSE,
    updated_by          TEXT NOT NULL DEFAULT 'system',
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_migration_runs_app ON migration_runs(app_id, attempt_number DESC);
CREATE INDEX idx_validation_jobs_run ON validation_jobs(run_id, job_type);
CREATE INDEX idx_rollouts_run ON rollouts(run_id, updated_at DESC);
CREATE INDEX idx_audit_events_run ON audit_events(run_id, created_at DESC);
