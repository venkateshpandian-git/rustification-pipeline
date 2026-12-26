# Enterprise Rustification Pipeline

Documentation, implementation plan, technical specifications, schemas, and architecture diagrams for an automated **Java / .NET → Rust migration, certification, and progressive rollout platform** — designed to be proven **locally on lightweight Kubernetes (`k3d` + Podman)** and promoted directly to **AWS (EKS, Step Functions, S3, Aurora PostgreSQL, ECR, ALB / Akamai)**.

---

## End-to-End Walkthrough Video

- **Annotated Screen Recording (`1440×900`, H.264 MP4, `1m 33s`):** [docs/demo/admin-walkthrough.mp4](docs/demo/admin-walkthrough.mp4) · [18-Chapter Guide](docs/demo/README.md)

---

## Architecture Diagrams (White Background)

| Environment | Vector (SVG) | Preview (PNG) | Notes |
|---|---|---|---|
| **Local Simulation Stack** (`k3d` + Podman) | [local-stack.svg](docs/diagrams/local-stack.svg) | [local-stack.png](docs/diagrams/local-stack.png) | Memory-conscious single-node K3s, MinIO, SFN Local, `rustify-cli`, ephemeral K8s Jobs, Traefik + Argo Rollouts |
| **AWS — Without MSK** *(Recommended)* | [aws-without-msk.svg](docs/diagrams/aws-without-msk.svg) | [aws-without-msk.png](docs/diagrams/aws-without-msk.png) | Serverless trigger: `S3 → EventBridge → SQS → Step Functions` (zero Kafka ops/VPC overhead) |
| **AWS — With MSK** *(Enterprise Bus)* | [aws-with-msk.svg](docs/diagrams/aws-with-msk.svg) | [aws-with-msk.png](docs/diagrams/aws-with-msk.png) | Kafka backbone: `S3 → EventBridge/Lambda → MSK Serverless → EventBridge Pipes → Step Functions` |

---

## Documentation Index

### Architecture & Planning
- [docs/architecture.md](docs/architecture.md) — End-to-end architecture, Local vs. AWS (without MSK) vs. AWS (with MSK) comparison, component parity table, and key architectural decisions
- [docs/implementation-plan.md](docs/implementation-plan.md) — Phased roadmap (M0–M4), local RAM budget (`podman machine` sizing), target repo layout for code scaffolding, and exit criteria
- [docs/gaps-and-backlog.md](docs/gaps-and-backlog.md) — Honest tracking of current POC gaps (ingestion, Step Functions wiring, K8s Jobs, metrics, AWS IaC) and planned fixes

### Technical Specifications
- [01 — Intake, Code Freeze & Versioning](docs/specs/01-intake-and-freeze.md) — Repo onboarding, `RepoProvider` abstraction (local fixtures vs. GitHub API), read-only freeze check, drift detection, and tagging (`v1.2.0`, `v1.2.0-freeze`, `v1.2.0-zdp1`, `v1.2.0-rs1`)
- [02 — `rustify-cli` Wrapper (`rust-anything`)](docs/specs/02-rustify-cli-spec.md) — CLI contract wrapping `erkamyaman/rust-anything` in `fixture` and `agent` modes, S3 landing zone prefixes, and Step Functions callback protocol
- [03 — Workflow & Parallel Validation Jobs](docs/specs/03-workflow-and-validation.md) — Step Functions Standard workflow, K8s Job Dispatcher, 4a–4d validation specs (`LEAN/Allium`, Unit + Cucumber BDD, Security/no-`unsafe`, Perf/Contract/Fuzz/DAST), and gating rules
- [04 — Data Model, API & Admin Panel](docs/specs/04-data-model-and-api.md) — Full re-run data model (no deltas), PostgreSQL schema notes, REST API endpoints, and Admin Panel / CISO reporting views
- [05 — Packaging, Staging & Progressive Rollout](docs/specs/05-staging-and-rollout.md) — Runtime-free static Rust images (`musl`/`distroless`), SBOM & signing, staging certification, and weighted canary (`1% → 10% → 70% → 100%`) with auto-rollback

### Starter Schemas
- [schemas/migration-schema.sql](schemas/migration-schema.sql) — Executable PostgreSQL 16 DDL covering portfolio inventory, code freeze checks, full migration runs, validation jobs, artifacts, rollouts, and audit events
- [schemas/state-machine.asl.json](schemas/state-machine.asl.json) — AWS Step Functions ASL (Standard Workflow) shared between Step Functions Local and AWS

---

## Core Design Principles

1. **Full re-run per migration attempt (no delta merging):** Upstream changes (e.g., `v1.2.0-zdp1`) trigger a new `migration_runs` record while preserving immutable history and pinned `source_commit_sha`.
2. **Code freeze enforcement & visibility:** Intake validates reachability and read-only status before starting; drift detection flags any post-freeze upstream mutation.
3. **Verify before rewriting, gate before staging:** `rustify-cli` wraps `erkamyaman/rust-anything` (`analyze → record → diff → gate`) alongside pluggable conversion modes (`fixture` for fast deterministic tests, `agent` for real conversions).
4. **Identical workflow & rollout semantics across Local and AWS:** The same Step Functions ASL JSON, container images, PostgreSQL schema, and Argo Rollouts progressive delivery specs run locally (`k3d` + Podman) and on AWS (EKS).
5. **Runtime-free Rust artifacts, side-by-side execution:** Rust ships as a static binary (`FROM scratch` / `distroless/static`, zero JVM/.NET CLR), running alongside the legacy service during `1%/99% → 10%/90% → 70%/30% → 100%` canary rollout.

---

## Quick Start (Local Verification & `k3d` + Podman Cluster)

### Run the end-to-end test suite immediately (no cluster needed)
```bash
python3 tests/test_end_to_end.py
cd samples/rust-fixture && cargo test --offline
```

### Run the Admin Panel UI locally (zero-dep SQLite mode)
```bash
python3 services/intake-api/app.py
# In a second terminal:
./scripts/seed-demo.sh
# Open http://localhost:8080/admin
```

### Spin up the full `k3d` (K3s) + Podman cluster
```bash
# One-time prerequisite on macOS (podman is already checked by bootstrap.sh):
brew install k3d kubectl helm

# Create single-node k3d cluster + local OCI registry + apply all manifests:
./infra/local/bootstrap.sh

# Clean up and free VM RAM when done:
./infra/local/teardown.sh
```

> **Note on `rust-anything`:** Install `erkamyaman/rust-anything` when switching `rustify-cli` from `--mode fixture` to `--mode agent`:
> `cargo install rust-anything` or `brew install erkamyaman/tap/rust-anything`.
