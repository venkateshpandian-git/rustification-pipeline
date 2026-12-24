# Spec 02 — `rustify-cli` Wrapper (`erkamyaman/rust-anything`)

## 1. Key Architectural Constraint

`erkamyaman/rust-anything` is an **analysis, scaffolding, behavior-recording, differential-checking, and gating harness** (`analyze → worth-it → record → bridge → diff → gate`, plus `app record` / `app wire` / `shadow` / `obligations`). It pairs with an AI coding agent that writes the Rust port — it is **not** a standalone one-shot Java/.NET transpiler.

Therefore, `rustify-cli` wraps `rust-anything` behind the **exact same async contract** as the future AWS black-box Rustification Service.

---

## 2. CLI Interface Contract

```bash
rustify-cli convert \
  --app-id <app_id> \
  --run-id <uuid> \
  --source-tag <v1.2.0-freeze> \
  --s3-origin-uri s3://rustification-landing/origin/<app_id>/<tag>/repo.tar.gz \
  --s3-dest-prefix s3://rustification-landing/destination/<app_id>/<run_id>/ \
  --s3-reports-prefix s3://rustification-landing/validation-results/<app_id>/<run_id>/RUST_ANYTHING_GATE/ \
  --mode <fixture | agent> \
  --task-token <sfn-task-token> \
  --db-url <postgres-dsn> \
  --s3-endpoint <http://minio:9000> \
  --sfn-endpoint <http://sfn-local:8083>
```

### Modes
| Mode | Use Case | Conversion Step |
|---|---|---|
| `fixture` | Fast, deterministic CI & local pipeline validation (no LLM cost) | Copies a pre-built sample Rust crate into the workspace, then runs `rust-anything diff` / `gate` checks against recorded fixture cases |
| `agent` | Real migration experiments | Runs `rust-anything analyze --whole-app` + `record`, invokes configured coding agent via MCP/CLI to implement `src/port.rs`, then runs `diff` + `gate` |

---

## 3. Execution Steps Inside `rustify-cli`

1. **Update DB:** Set `migration_runs.conversion_status = 'CONVERTING'` and `validation_jobs` row (`job_type = 'RUST_ANYTHING_GATE'`) to `RUNNING`.
2. **Fetch Frozen Source:** Download and verify SHA-256 of `repo.tar.gz` from `/origin`.
3. **Analyze & Record:** Run `rust-anything analyze . --whole-app` and `rust-anything record` (or `app record` for HTTP/CLI services) to capture baseline behavior.
4. **Convert:** Execute `fixture` or `agent` conversion step to produce the Rust workspace (with `Cargo.toml`, `src/`, tests, and Dockerfile).
5. **Diff & Gate:** Run `rust-anything diff`, `rust-anything obligations --check`, and `rust-anything gate`.
   - Map outcome to:
     - `VALIDATED` — gate passes, zero unresolved obligations, all recorded cases match.
     - `NOT_VALIDATED` — Rust code produced and uploaded, but gate found mismatches/obligations (still proceeds to parallel validation jobs for full diagnostic report, then lands in `NEEDS_REVIEW` at the aggregator gate).
     - `FAILED` — conversion crashed, timed out, or emitted no buildable Rust crate.
6. **Upload Outputs to S3 / MinIO:**
   - `/destination/<app_id>/<run_id>/rust-repo.tar.gz` + `conversion-manifest.json`
   - `/validation-results/<app_id>/<run_id>/RUST_ANYTHING_GATE/report.json`
7. **Update DB & Callback Step Functions:**
   - Update `migration_runs.s3_dest_uri`, `conversion_status`, and `validation_jobs` row (`PASS` / `FAIL` / `ERROR`, `summary_json`).
   - Invoke `SendTaskSuccess` (for `VALIDATED` / `NOT_VALIDATED`) or `SendTaskFailure` (for `FAILED`).

---

## 4. Callback Payload Contract (`SendTaskSuccess`)

```json
{
  "run_id": "2c8b2f8d-...",
  "app_id": "payments-auth-svc",
  "status": "VALIDATED",
  "s3_dest_uri": "s3://rustification-landing/destination/payments-auth-svc/2c8b2f8d-.../rust-repo.tar.gz",
  "report_s3_uri": "s3://rustification-landing/validation-results/payments-auth-svc/2c8b2f8d-.../RUST_ANYTHING_GATE/report.json",
  "summary": {
    "mode": "FIXTURE",
    "recorded_cases": 42,
    "matched_cases": 42,
    "obligations_remaining": 0,
    "rust_anything_version": "0.x.y"
  }
}
```

---

## 5. S3 / MinIO Landing Zone Layout

```text
s3://rustification-landing/
├── source/<app_id>/<tag>/
│   └── repo.tar.gz
├── origin/<app_id>/<tag>/
│   ├── repo.tar.gz
│   └── manifest.json                  # commit SHA, tag, freeze proof, language, LOC
├── destination/<app_id>/<run_id>/
│   ├── rust-repo.tar.gz
│   └── conversion-manifest.json       # mode, duration, validated/not_validated
├── validation-results/<app_id>/<run_id>/<job_type>/
│   ├── report.json                    # normalized pass/fail summary
│   └── logs.txt / artifacts.*         # raw tool output (clippy, audit, k6, ZAP, Lean)
└── artifacts/<app_id>/<run_id>/
    ├── sbom.cdx.json
    ├── image-manifest.json            # digest, legacy MB vs rust MB, signature ref
    └── release-evidence.json          # CISO audit bundle
```
