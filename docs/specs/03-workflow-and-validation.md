# Spec 03 — Workflow Orchestration & Parallel Validation Jobs

## 1. Orchestration Model

- **Definition:** [schemas/state-machine.asl.json](../../schemas/state-machine.asl.json) — **AWS Step Functions Standard Workflow**.
- **Portability:** The exact same ASL runs on **Step Functions Local** (`k3d` + Podman) and **AWS Step Functions**.
- **Triggering:**
  - *Local:* MinIO upload webhook → `event-relay` → `StartExecution`.
  - *AWS without MSK:* S3 → EventBridge → SQS → `StartExecution`.
  - *AWS with MSK:* S3 → EventBridge → Lambda → MSK Serverless → EventBridge Pipes → `StartExecution`.

---

## 2. K8s Job Dispatcher (Local & EKS Pattern)

Because Step Functions Local cannot natively launch Kubernetes Jobs, a lightweight **`job-dispatcher`** (~20 MB Go/Python/Rust service) bridges SFN callbacks to ephemeral K8s `Job` pods:

1. Receives job message containing `run_id`, `job_type`, S3 URIs, and `task_token`.
2. Respects `MAX_CONCURRENT_JOBS` (`1` or `2` locally to protect laptop RAM; higher/unlimited on AWS EKS).
3. Inserts/updates `validation_jobs` row to `RUNNING` in PostgreSQL.
4. Creates a K8s `Job` in namespace `validation` with:
   - `ttlSecondsAfterFinished: 60` (frees RAM promptly)
   - Shared read-write PVC for Cargo registry/target cache
   - Explicit CPU/memory requests and limits
5. Watches pod completion, reads normalized `report.json` uploaded to MinIO `/validation-results`, updates `validation_jobs` (`PASS` / `FAIL` / `ERROR` + `summary_json`), and invokes `SendTaskSuccess` / `SendTaskFailure` back to Step Functions.

---

## 3. Parallel Validation Tracks (4a–4d)

All four tracks are configurable (required vs. optional per app/wave via `is_required`):

| Track | `job_type` | Container Checks | Key `summary_json` Fields | Default Gate Rule |
|---|---|---|---|---|
| **4a** | `LEAN_ALLIUM` | **Allium CLI** behavioral spec & lifecycle validation (default across all services); optional **Lean 4** proof check for high-criticality pure modules | `allium_passed`, `invariants_checked`, `lean_proofs_passed`, `lean_skipped` | Required (Allium pass; Lean required only if tagged critical) |
| **4b** | `UNIT_BDD` | `cargo test --all-targets` + **Cucumber-rs** BDD acceptance tests supplied by app teams | `unit_passed`, `unit_failed`, `bdd_scenarios_passed`, `bdd_scenarios_failed` | Required (`failed == 0`) |
| **4c** | `SECURITY_QUALITY` | Strict **`no unsafe`** check (`#![forbid(unsafe_code)]` + AST grep), `cargo clippy -- -D warnings`, `cargo audit`, `cargo deny`, **Trivy** filesystem/SCA scan | `unsafe_count`, `clippy_errors`, `clippy_warnings`, `critical_cves`, `high_cves`, `license_violations` | Required (`unsafe_count == 0`, `clippy_errors == 0`, `critical_cves == 0`) |
| **4d** | `PERF_CONTRACT_DAST` | **OpenAPI / Schemathesis** (or Pact) contract parity check, **k6** latency/throughput smoke test, optional **fuzzing** smoke, **OWASP ZAP** baseline scan (against isolated test pod) | `contract_mismatches`, `k6_p95_ms`, `k6_error_pct`, `zap_high_alerts`, `zap_medium_alerts` | Required for contract (`0` mismatches) & ZAP high (`0`); k6 warns/fails vs legacy baseline |

> **Security note for DAST / pentest jobs:** Always run in isolated network-policy-restricted pods pointing only at explicitly allowlisted ephemeral test service URLs — never arbitrary external hosts.

---

## 4. Aggregation & Gating Policy

`AggregateAndGate` computes `migration_runs.gate_status`:

- **`PASS`** → Conversion was `VALIDATED` **and** every `is_required = true` job returned `PASS`. Advances to `BuildPackageAndStage`.
- **`NEEDS_REVIEW`** → No hard security/test failure, **but** conversion was `NOT_VALIDATED` or a non-critical warning occurred (e.g., `k6_p95_ms` slightly slower than legacy, medium ZAP alert). Halts for human review in Admin Panel.
- **`FAIL`** → Any hard failure: `unsafe_count > 0`, `critical_cves > 0`, failing unit/BDD tests, contract mismatch, or required Allium/Lean failure. Blocks staging promotion.

Every decision emits an immutable record in `audit_events` (`GATE_PASSED`, `GATE_NEEDS_REVIEW`, or `GATE_FAILED`).
