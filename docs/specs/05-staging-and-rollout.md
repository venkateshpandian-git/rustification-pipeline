# Spec 05 — Packaging, Staging & Progressive Rollout

## 1. Runtime-Free Rust Packaging

The migrated Rust service compiles to a **static native binary with no language runtime** (no JVM, no .NET CLR):

- Target: `x86_64-unknown-linux-musl` or `aarch64-unknown-linux-musl` (matching Apple Silicon / Graviton nodes cleanly).
- Container base: `FROM scratch` or `gcr.io/distroless/static-debian12:nonroot`.
- Typical size: **~10–25 MB** vs. ~200–450 MB for equivalent Java/.NET images.
- Supply-chain artifacts uploaded to `/artifacts/<app_id>/<run_id>/`:
  - CycloneDX SBOM (`cargo-cyclonedx` / Syft)
  - Image signature (Cosign locally; **AWS Signer / Notary** on AWS)
  - `image-manifest.json` recording digest, legacy vs. Rust image size, and build provenance.

---

## 2. Staging Deployment & Release Readiness

1. Push signed image digest to **Local OCI Registry** (`k3d` registry) or **Amazon ECR**.
2. Deploy to namespace **`staging`** with production-like config, read-only root filesystem, non-root UID, and minimal CPU/memory requests.
3. Run `STAGING_READINESS` smoke, integration, and security checks (updating `validation_jobs` and `artifacts.staging_status = 'VERIFIED'`).
4. Human/policy gate records **`GO`** or **`NO_GO`** in the Admin Panel (`artifacts.readiness_decision`), emitting an audit event before canary rollout begins.

---

## 3. Side-by-Side Execution & Progressive Rollout

During rollout, **both** versions run simultaneously in Kubernetes (`prod-sim` locally / `prod` on EKS):
- **Control (`legacy`):** Original Java or .NET service (with full runtime).
- **Canary (`rust`):** New static Rust binary (no VM runtime).

### Traffic Shifting Ladder (Matches CISO Slide)

| Step | Legacy / Rust Weight | Purpose | Exit / Advance Gate |
|---|---|---|---|
| **0 (Optional)** | `100% / 0%` (+ shadow mirror) | Diff responses on live read/idempotent traffic with zero user impact | Parity diff < 0.1%, no crashes |
| **1** | **`99% / 1%`** | Initial canary blast-radius check | Error rate ≤ baseline + 0.1%, p95 ≤ legacy p95 |
| **2** | **`90% / 10%`** | Early load & concurrency validation | Stable across soak window (e.g., 5 min local / 1–24 h prod) |
| **3** | **`30% / 70%`** | Majority Rust traffic; legacy warm for instant fallback | Memory/CPU healthy, zero security/WAF anomalies |
| **4** | **`0% / 100%`** | **Fail Forward — Rust Only** | Legacy pods scaled down/retired after hold period |

### Traffic Plane Mapping

| Environment | Security / WAF Layer | Weighted Router | Rollout Controller |
|---|---|---|---|
| **Local (`k3d` + Podman)** | Optional Coraza / rule filter | **Traefik** (built into K3s) weighted IngressRoute / HTTPRoute | **Argo Rollouts** + **VictoriaMetrics** analysis template |
| **AWS (Internal)** | **AWS WAF** | **Internal ALB** weighted target groups (AWS Load Balancer Controller) | **Argo Rollouts** (on EKS) + **AMP / CloudWatch** alarms |
| **AWS (External DMZ)** | **Akamai Kona / App & API Protector** | **Akamai** weighted origin/pool routing | Admin Panel / CI webhook updating Akamai weights + telemetry alarms |

---

## 4. Automatic Rollback Policy

Argo Rollouts polls metrics continuously during steps 1–3. Immediate rollback to **`100% legacy / 0% Rust`** triggers if any threshold breaches across two consecutive intervals:
- `5xx error rate > 1.0%` (or `> 2×` legacy baseline)
- `p95 latency > 1.25×` legacy baseline
- `parity_diff_pct > 0.5%` (during shadow/canary diffing)
- Pod crash loop / OOMKill detected

Every weight transition, manual pause, and automated rollback writes a new row in `rollouts` and an `audit_events` record (`ROLLOUT_WEIGHT_CHANGED`, `AUTO_ROLLBACK`, `ROLLOUT_PROMOTED`).
