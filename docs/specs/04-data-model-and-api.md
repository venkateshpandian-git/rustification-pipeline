# Spec 04 — Data Model, REST API & Admin Panel

## 1. Data Model

Executable DDL lives in [schemas/migration-schema.sql](../../schemas/migration-schema.sql).

Core entity relationships:
- `applications` (1) → (N) `freeze_checks` (reachability, `is_read_only`, drift & exception ticket audit history)
- `applications` (1) → (N) `migration_runs` (every re-submission / zero-day patch is a full re-run with incremented `attempt_number`)
- `migration_runs` (1) → (N) `validation_jobs` (updated live as each 4a–4d job runs)
- `migration_runs` (1) → (0..1) `artifacts` (image digest, SBOM, size comparison, staging Go/No-Go sign-off)
- `migration_runs` (1) → (0..N) `rollouts` (`legacy_weight` / `rust_weight` progression & telemetry snapshots)
- `audit_events` (append-only compliance log for CISO evidence export)

---

## 2. REST API Surface (`intake-api`)

### Portfolio, Onboarding & Code Freeze
- `POST /api/v1/apps` — Onboard repo (owner, wave, repo URL, language, runtime, volume metadata)
- `GET /api/v1/apps` — List portfolio with latest freeze & migration status (filter by wave, language, stage, drift)
- `GET /api/v1/apps/{app_id}` — Detailed app profile, metadata, freeze state, run history
- `POST /api/v1/apps/{app_id}/freeze-check` — Trigger live reachability + `is_read_only` + SHA drift check (records row in `freeze_checks`)
- `POST /api/v1/apps/{app_id}/freeze-override` — Record zero-day exception ticket (`EXCEPTION_ONLY`) or toggle mock `is_read_only` (local only)

### Migration Runs & Validation
- `POST /api/v1/apps/{app_id}/runs` — Submit a **full migration run** (creates immutable `/origin` snapshot, increments `attempt_number`, starts Step Functions execution)
- `GET /api/v1/runs/{run_id}` — Full run state, conversion result, all validation jobs, artifact, rollout
- `GET /api/v1/runs/{run_id}/jobs` — Live status matrix for 4a–4d + `RUST_ANYTHING_GATE` + S3 report links
- `POST /api/v1/runs/{run_id}/jobs/{job_type}/report` — Internal callback endpoint used by jobs/dispatcher to update `validation_jobs` status in Postgres

### Staging Readiness & Rollout Control
- `POST /api/v1/runs/{run_id}/readiness` — Record **Go / No-Go** approval (updates `artifacts.readiness_decision`, `approved_by`, logs `audit_events`)
- `GET /api/v1/runs/{run_id}/rollout` — Current traffic split (`legacy_weight` / `rust_weight`) + live telemetry (error rate, p95, parity diff)
- `POST /api/v1/runs/{run_id}/rollout/weight` — Adjust canary knob (`1`, `10`, `70`, `100`, or `0` rollback) via Argo Rollouts / Traefik / ALB adapter
- `POST /api/v1/runs/{run_id}/rollout/pause` — Freeze current weight during investigation

### Reporting & CISO Audit Export
- `GET /api/v1/reports/executive` — Aggregate funnel metrics across portfolio (200+ DMZ apps)
- `GET /api/v1/runs/{run_id}/evidence-bundle` — Downloadable JSON/ZIP bundle (freeze proof, tags, validation summaries, SBOM ref, Go/No-Go sign-off, rollout timeline)

---

## 3. Admin Panel Views & Reporting Spec

1. **Portfolio / CISO Executive Summary**
   - Total onboarded apps vs. target portfolio, grouped by wave and language (`JAVA` / `DOTNET`).
   - Stage funnel counts: `Intake → Rustifying → Validating → Staging → Canary → 100% Rust`.
   - Pass / Fail / Needs-Review counts, re-migration counts (`ZERO_DAY_PATCH` / `UPSTREAM_CHANGE`), and median cycle time per stage.
2. **Intake & Code Freeze Compliance View**
   - Reachability status, **`is_read_only` badge**, live **Check Freeze** button, last-checked timestamp.
   - Zero-day exception ticket references and **`DRIFT_DETECTED`** warnings.
   - Full inventory metadata: owner team, stack/framework, runtime version, LOC/volume, dependency count, tags (`pre-freeze`, `freeze`, `zdp`, `rs`).
3. **Migration Run Detail & History View**
   - Every full attempt (`attempt #1`, `#2`, …) with tag, commit SHA, trigger reason, and side-by-side outcome comparison.
   - Live validation matrix across `RUST_ANYTHING_GATE`, `LEAN_ALLIUM`, `UNIT_BDD`, `SECURITY_QUALITY` (**`unsafe` count**, Clippy, CVEs), and `PERF_CONTRACT_DAST`, with links to raw MinIO/S3 reports.
4. **Staging & Release Readiness View**
   - OCI/ECR image digest, **image footprint comparison** (legacy JVM/.NET MB vs. Rust static MB), SBOM link, signature status, staging test result, and **Go / No-Go** sign-off control.
5. **Canary Rollout & Telemetry Control View**
   - Weight slider/presets: **`0% (Shadow)` | `1%` | `10%` | `70%` | `100% Rust`**, plus **Pause** and **Emergency Rollback (0%)**.
   - Live charts: Rust vs. legacy 5xx error rate, p95/p99 latency, memory/CPU, and response parity mismatch rate.
6. **Audit & Evidence Export View**
   - Filterable `audit_events` log and one-click evidence bundle download per run.
