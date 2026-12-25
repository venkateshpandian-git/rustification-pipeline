# Admin Console End-to-End Walkthrough

Annotated **1440×900 H.264 MP4** presentation (`1m 33s`, `5.24 MB`) weaving **7 executive slides** with **11 live annotated Admin Console captures** recorded against the running **`k3d` + Podman** cluster (`PostgreSQL 16` · `MinIO S3` · `Traefik` weighted canary):

- **Video:** [admin-walkthrough.mp4](admin-walkthrough.mp4)

## Chapters

| Timestamp | Scene | What It Covers |
|---|---|---|
| `0:00` | Slide — Overall Goal | Mission: converting Java & .NET to verified, runtime-free Rust (4 high-level stages, no stack yet) |
| `0:05` | Slide — Stages & Stack | Full tech stack powering Stage 1–4, highlighting **`★ CONVERSION HAPPENS HERE`** |
| `0:12` | Live UI — Dashboard | Portfolio KPIs, stage funnel, and live backend pills (`DB: postgresql`, `S3: s3-minio`, `Traefik: live`) |
| `0:16` | Live UI — Onboard Repo | Creating **`orders-pricing-svc`** (location, description, stack, size, read-only freeze, initial run) |
| `0:21` | Live UI — Repo Detail | Metadata header, freeze controls, size/LOC breakdown, and DB-backed **`RUN-0005`** |
| `0:25` | Live UI — Queued Run | Run header (`RUN-0005`, UUID, SHA, 6-stage stepper) and **`▶ Run Pipeline Now`** |
| `0:28` | Slide — `rust-anything` | What works **without an LLM** vs. **with an LLM**, plus **`src/port.rs`** vs. generated `lib.rs` bridge glue |
| `0:36` | Live UI — Build & Static | All 4 gates (`RUST_ANYTHING_GATE`, `LEAN_ALLIUM`, `UNIT_BDD`, `SECURITY_QUALITY`) turning **`PASS`** |
| `0:40` | Slide — Allium & Lean 4 | How behavioral specs (**Allium**) and formal proofs (**Lean 4**) validate migrated code (`4a`) |
| `0:47` | Live UI — MinIO Viewer | Clicking a report link to load live `report.json` straight from **`s3-minio`** |
| `0:51` | Slide — Other Gates | Unit + Cucumber BDD (`4b`), no-`unsafe`/clippy/SCA (`4c`), k6/contract/fuzz/OWASP ZAP (`4d`) |
| `0:58` | Live UI — Pre-Canary | `PERF_CONTRACT_DAST`, legacy JVM (`216 MB`) vs static Rust (`0.46 MB`), SBOM link, **`Approve GO`** |
| `1:02` | Slide — Shadow & Canary | `0% Shadow → 1% → 10% → 70% → 100%` ladder, auto-rollback guardrails, measured footprint |
| `1:08` | Live UI — 10% Canary | Live Traefik patch (`90/10%`) + 40-req probe (`java-jvm: 36 | rust-static: 4`) |
| `1:13` | Live UI — 70% Canary | Live Traefik patch (`30/70%`) + 40-req probe (`rust-static: 28 | java-jvm: 12`, **`p50: 8.97 ms`**) |
| `1:17` | Live UI — Feature Flags | Persisted PostgreSQL toggles controlling Allium, Lean, zero-unsafe, shadowing, rollback, agent mode |
| `1:21` | Live UI — Audit & Logs | Structured live pipeline log console capturing every step |
| `1:24` | Slide — Local vs. AWS | 1:1 mapping from local `k3d` + Podman POC to target AWS production stack |
