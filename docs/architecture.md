# Architecture Overview

## 1. End-to-End Lifecycle

The platform automates the migration of **200+ DMZ applications** (starting with Java and .NET) to Rust across four gated stages:

1. **Intake & Code Freeze** — Onboard repo, verify reachability and read-only code freeze status, capture stack/volume/runtime metadata, tag (`v1.2.0-freeze` / `v1.2.0-zdp1`), and stage the immutable snapshot into S3 (`/source` → `/origin`).
2. **Rustification & Parallel Validation** — Orchestrated by **AWS Step Functions (Standard)**. Invokes the conversion service/CLI asynchronously via `.waitForTaskToken`, writes converted Rust code to `/destination`, then fans out configurable parallel validation jobs (4a–4d) writing reports to `/validation-results` and live status to PostgreSQL.
3. **Packaging, Staging & Release Readiness** — Compiles Rust as a **runtime-free static binary** (`FROM scratch` or `distroless/static`, no JVM/.NET CLR), generates SBOM and signatures, pushes to ECR / local OCI registry, deploys to staging, runs release-readiness checks, and records **Go / No-Go** approval.
4. **Progressive Canary Rollout** — Runs legacy (Java/.NET) and Rust **side-by-side**, shifting traffic gradually behind security/WAF protection: **`1%/99% → 10%/90% → 70%/30% → 100% Rust (Fail Forward)`**, with automated rollback on SLO breaches.

---

## 2. Three Reference Architectures

Diagrams (white background, print/slide ready):
- **Local Stack (`k3d` + Podman):** [local-stack.svg](diagrams/local-stack.svg) | [local-stack.png](diagrams/local-stack.png)
- **AWS Without MSK (Recommended):** [aws-without-msk.svg](diagrams/aws-without-msk.svg) | [aws-without-msk.png](diagrams/aws-without-msk.png)
- **AWS With MSK (Enterprise Event Bus):** [aws-with-msk.svg](diagrams/aws-with-msk.svg) | [aws-with-msk.png](diagrams/aws-with-msk.png)

### Side-by-Side Component Parity

| Pipeline Layer | Local Simulation (`k3d` + Podman) | AWS Without MSK *(Recommended)* | AWS With MSK *(Kafka Backbone)* |
|---|---|---|---|
| **Repo Intake / Freeze Check** | `RepoProvider` (`LocalMockProvider` + flag) | `RepoProvider` (`GitHubProvider` API) | `RepoProvider` (`GitHubProvider` API) |
| **Object Storage (Landing Zone)** | **MinIO** (S3 API, versioned buckets) | **Amazon S3** (versioned, KMS) | **Amazon S3** (versioned, KMS) |
| **Event Ingestion / Trigger** | MinIO webhook → **Go/Python Event Relay** (~20 MB) | **S3 Event Notifications → EventBridge → SQS (+DLQ)** | **S3 → EventBridge → Lambda Producer → MSK Serverless → EventBridge Pipes** |
| **Workflow Orchestration** | **AWS Step Functions Local** (exact ASL JSON) | **AWS Step Functions (Standard)** | **AWS Step Functions (Standard)** |
| **Conversion Engine** | **`rustify-cli`** wrapping `erkamyaman/rust-anything` (`fixture` / `agent` mode) | Black-box **Rustification Service** (AWS Transform / agentic service behind callback API) | Black-box **Rustification Service** (same callback API) |
| **Validation Job Execution** | **K8s Job Dispatcher** → ephemeral K3s `Job` pods (`MAX_CONCURRENT_JOBS=1..2`) | **Amazon EKS Jobs** (`eks:runJob.sync` or dispatcher) / **AWS CodeBuild** | **Amazon EKS Jobs** / **AWS CodeBuild** |
| **Artifact Registry** | **Local OCI Registry** (`registry:2` / Zot) | **Amazon ECR** + **AWS Signer** + SBOM (+ CodeArtifact for crates) | **Amazon ECR** + **AWS Signer** + SBOM (+ CodeArtifact for crates) |
| **State Database** | **PostgreSQL 16** (tuned low RAM) | **Amazon Aurora PostgreSQL** (Serverless v2) | **Amazon Aurora PostgreSQL** (Serverless v2) |
| **Runtime Compute** | **K3s (via `k3d` on Podman)** — single node | **Amazon EKS** (namespaces: `platform`, `validation`, `staging`, `prod`) | **Amazon EKS** |
| **Edge Security / WAF** | Optional **Coraza / ModSecurity** (or simulated rule filter) | **AWS WAF** / **Akamai Kona** (security, rate limit, bot control) | **AWS WAF** / **Akamai Kona** |
| **Weighted Canary Router** | **Traefik** (built into K3s) + **Argo Rollouts** | **Internal ALB weighted target groups** or **Akamai** + **Argo Rollouts** | **Internal ALB weighted target groups** or **Akamai** + **Argo Rollouts** |
| **Observability / Telemetry** | **VictoriaMetrics** (Prometheus API, ~60 MB) + optional Grafana | **Amazon Managed Prometheus / CloudWatch** + Grafana | **Amazon Managed Prometheus / CloudWatch** + Grafana |
| **Admin Panel & Reporting** | Lightweight web UI + FastAPI/Axum REST API | Same UI/API hosted in EKS behind SSO | Same UI/API hosted in EKS behind SSO |

---

## 3. AWS Without MSK vs. AWS With MSK

| Dimension | AWS Without MSK *(Recommended)* | AWS With MSK |
|---|---|---|
| **Ingestion Path** | `S3 → EventBridge → SQS → SFN` | `S3 → EventBridge → Lambda → MSK Serverless → EventBridge Pipes → SFN` |
| **Why It Works** | Native AWS integrations end-to-end; zero custom polling or Kafka producer glue | Preserves enterprise Kafka event log if multiple teams consume migration events |
| **Cost & Idle Overhead** | Near-zero idle cost (pay per event) | Higher baseline cost + VPC/ENI/IAM Kafka overhead |
| **Failure Handling & Replay** | SQS Dead Letter Queue + S3 versioning + EventBridge Archive/Replay | Kafka topic retention + consumer offset replay + Pipes retry/DLQ |
| **When to Choose** | **Default for this program** — repo migrations are discrete, low-to-medium volume, long-running jobs | Only if Kafka/MSK is already a mandated enterprise event backbone or consumed by many downstream analytics/audit systems |

---

## 4. Key Architectural Decisions (ADRs)

1. **Do NOT use AWS WAF for weighted traffic splitting:** WAF handles security, filtering, and rate limits. Weighted canary routing (`1%/99% → 10%/90% → 70%/30% → 100%`) belongs at **ALB Weighted Target Groups** / **Akamai** / **Traefik + Argo Rollouts**.
2. **Use Step Functions Standard (not Express):** Standard workflows support `.waitForTaskToken` callbacks up to 1 year, full execution history, and safe parallel orchestration.
3. **Wrap `erkamyaman/rust-anything` with explicit modes:** `rust-anything` is a verification/scaffolding/gate harness paired with a code-writing agent — not a standalone Java/.NET transpiler. `rustify-cli` isolates `fixture` (deterministic pipeline tests) vs. `agent` (real conversion) behind the same callback contract as the future AWS service.
4. **Full re-run model (no deltas):** Upstream changes such as zero-day patches (`v1.2.0-zdp1`) trigger a new `migration_runs` attempt against a new immutable `/origin` snapshot. Historical runs are never mutated.
5. **Dual-tier formal validation (4a):** Use **Allium** (+ differential parity via `rust-anything`) as the broad baseline gate across all services, and reserve **Lean 4** (or Kani/Verus) for high-criticality pure modules.
6. **Runtime-free Rust artifacts, side-by-side hosting:** Rust services ship without a JVM or .NET CLR (`musl` static binary in `FROM scratch` / `distroless/static`). Both legacy and Rust containers run simultaneously in K8s during progressive rollout.
7. **Traffic shadowing recommended before 1% canary:** Mirror read/idempotent traffic at 0% user impact to diff legacy vs. Rust responses before turning on 1% live traffic.
8. **PostgreSQL over DynamoDB for program governance:** Although DynamoDB integrates natively with Step Functions, this program requires portfolio dashboards (200+ apps), freeze compliance reports, attempt comparisons, and CISO audit exports — making **PostgreSQL** the cleaner single source of truth.
