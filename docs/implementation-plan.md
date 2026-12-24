# Implementation Plan

## 1. Guiding Constraints

- **Low local memory footprint:** Target **4–6 GB RAM** allocated to `podman machine` on macOS using single-node **`k3d` (K3s)** — no Docker Desktop, no JVM Kafka/ElasticMQ, no Istio.
- **Direct EKS portability:** Use standard K8s manifests, Helm charts, Argo Rollouts CRDs, PostgreSQL DDL, and the exact same Step Functions ASL JSON locally and in AWS.
- **Deterministic before AI-heavy:** Build and prove every gate in `--mode fixture` first, then layer in `--mode agent` with `erkamyaman/rust-anything` and real Java/.NET sample repos.

---

## 2. Target Code Repository Layout (When Scaffolding Begins)

```text
rustification-pipeline/
├── docs/                          # Architecture, specs, diagrams, plan (this phase)
├── schemas/                       # SQL DDL + Step Functions ASL JSON
├── infra/
│   └── local/
│       ├── bootstrap.sh           # Creates podman machine + k3d cluster + local registry
│       ├── teardown.sh            # Cleanly removes cluster and frees RAM
│       └── manifests/
│           ├── platform/          # MinIO, Postgres, SFN Local, Relay, Dispatcher, Admin API/UI
│           ├── rollout/           # Argo Rollouts, Traefik weighted routes, VictoriaMetrics
│           ├── staging/           # Staging namespace + RBAC
│           └── prod-sim/          # Legacy + Rust Rollout manifests
├── services/
│   ├── intake-api/                # Repo onboarding, RepoProvider, freeze checks, Admin REST API
│   ├── admin-ui/                  # Lightweight portfolio, freeze, run history, rollout knob UI
│   ├── event-relay/               # MinIO webhook -> SFN Local starter (~20 MB)
│   ├── rustify-cli/               # Wrapper around erkamyaman/rust-anything (fixture | agent)
│   └── job-dispatcher/            # SFN callback worker -> creates/watches ephemeral K8s Jobs
├── jobs/
│   ├── 4a-lean-allium/            # Containerized Allium CLI + optional Lean 4 proof runner
│   ├── 4b-unit-bdd/               # cargo test + cucumber-rs BDD runner
│   ├── 4c-security-quality/       # no-unsafe check, clippy, cargo-audit, cargo-deny, Trivy
│   └── 4d-perf-contract-dast/     # k6 smoke, OpenAPI/Schemathesis contract check, ZAP baseline
├── samples/
│   ├── legacy-app/                # Minimal Java Spring Boot (-Xmx256m) or ASP.NET Core API
│   └── rust-fixture/              # Equivalent Axum static musl service + BDD/contract tests
└── scripts/
    └── seed-demo.sh               # Onboards sample repo, simulates freeze & zero-day re-run
```

---

## 3. Local Memory Budget (`podman machine` = 4–6 GB)

| Namespace / Component | Idle RAM | Peak RAM | Low-Memory Tuning |
|---|---|---|---|
| K3s control plane + Traefik | ~700–900 MB | ~900 MB | Single node, disable unneeded addons |
| `platform`: MinIO, Postgres, SFN Local, Registry, Relay, Dispatcher, Admin API/UI | ~500–700 MB | ~800 MB | Cap SFN Local JVM heap (`-Xmx256m`); Postgres `shared_buffers=64MB` |
| `prod-sim`: Legacy app + Rust static binary | ~300–450 MB | ~500 MB | Java `-Xmx256m` (or lean .NET); Rust uses ~5–15 MB |
| `rollout`: Argo Rollouts + VictoriaMetrics | ~120–180 MB | ~250 MB | Single-node VictoriaMetrics instead of full Prometheus + Grafana |
| `validation`: Ephemeral K8s `Job` pods | **0 MB** | ~0.5–1.5 GB | `MAX_CONCURRENT_JOBS=1` or `2`; `ttlSecondsAfterFinished: 60`; shared Cargo cache PVC |
| **Total** | **~1.7–2.2 GB** | **~3.5–4.0 GB** | Safe on a 16 GB laptop when Docker Desktop is stopped |

---

## 4. Phased Milestones & Exit Criteria

### M0 — Cluster & Platform Skeleton
- Create `infra/local/bootstrap.sh` (`podman machine` + `k3d` cluster + local OCI registry).
- Deploy `platform` namespace: MinIO (with `/source`, `/origin`, `/destination`, `/validation-results`, `/artifacts` buckets/prefixes), PostgreSQL (loaded with `schemas/migration-schema.sql`), Step Functions Local (loaded with `schemas/state-machine.asl.json`).
- **Exit criterion:** Cluster idles under ~2.2 GB RAM; MinIO, Postgres, and SFN Local pass health checks.

### M1 — Intake, Freeze Check, Event Relay & Callback Loop
- Implement `intake-api` with `LocalMockProvider` (local reference repo upload, reachability check, toggleable `is_read_only` freeze status, drift check, full re-run creation).
- Implement `event-relay` (MinIO upload webhook → starts SFN execution with `run_id`).
- Implement `rustify-cli` in `--mode fixture` (pulls `/origin`, writes `/destination`, updates Postgres, calls `SendTaskSuccess` / `SendTaskFailure`).
- **Exit criterion:** Onboarding a repo triggers a full workflow run through callback with zero manual steps; toggling a zero-day tag (`v1.2.0-zdp1`) creates `attempt_number = 2` without altering attempt #1.

### M2 — Ephemeral K8s Validation Jobs (4a–4d) & Gating
- Implement `job-dispatcher` (`waitForTaskToken` → spawns K8s `Job` pods honoring `MAX_CONCURRENT_JOBS`, collects logs/exit codes, updates `validation_jobs` table in Postgres, calls back to SFN).
- Containerize real checks:
  - `4a-lean-allium`: Allium spec check + one focused Lean 4 proof module.
  - `4b-unit-bdd`: `cargo test` + Cucumber-rs BDD suite.
  - `4c-security-quality`: strict `#![forbid(unsafe_code)]` / AST scan, `cargo clippy -D warnings`, `cargo audit`, `cargo deny`, Trivy.
  - `4d-perf-contract-dast`: low-VU k6 smoke test, OpenAPI/Schemathesis contract parity test, ZAP baseline.
- Add `rustify-cli --mode agent` integration notes/adapter for real `erkamyaman/rust-anything` runs.
- **Exit criterion:** All four jobs update Postgres live, upload reports to MinIO `/validation-results`, and deliberately failing one job (e.g., injecting an `unsafe` block) blocks promotion to staging.

### M3 — Packaging, Staging Certification & Progressive Rollout
- Build static `musl` Rust image (`FROM scratch` or `distroless/static`), generate CycloneDX SBOM, push digest to local OCI registry, deploy to `staging`, run readiness check, record **Go / No-Go**.
- Deploy legacy + Rust in `prod-sim` behind **Traefik + Argo Rollouts** with VictoriaMetrics analysis template.
- Run k6 traffic generator simulating **`0% shadow → 1% → 10% → 70% → 100%`**.
- **Exit criterion:** Happy-path completes at 100% Rust; injected 5xx error rate during the 10% step automatically rolls back to 0% Rust / 100% legacy.

### M4 — Admin Panel & AWS Transfer Readiness
- Build lightweight `admin-ui` covering all 6 reporting views defined in [specs/04-data-model-and-api.md](specs/04-data-model-and-api.md) (including freeze check button, rollout knob/pause/rollback, and audit export bundle).
- Package AWS Terraform/CDK blueprint swapping only endpoints/adapters (`GitHubProvider`, S3 + EventBridge + SQS, Aurora Postgres, ECR, ALB/Akamai + Argo Rollouts on EKS).
- **Exit criterion:** End-to-end demo script runs cleanly from repo intake to 100% Rust rollout with downloadable CISO evidence bundle.
