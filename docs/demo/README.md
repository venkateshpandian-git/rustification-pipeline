# Admin Console End-to-End Walkthrough

Annotated **1440×900 H.264 MP4** walkthrough (`52s`, `3.15 MB`) recorded live against the running **`k3d` + Podman** cluster (`PostgreSQL 16` · `MinIO S3` · `Traefik` weighted canary):

- **Video:** [admin-walkthrough.mp4](admin-walkthrough.mp4)

## Chapters

| Scene | Timestamp | What It Shows |
|---|---|---|
| Title | `0:00` | Enterprise Rustification Console overview & stack pills |
| 1. Dashboard | `0:03` | Live backend status pills (`DB: postgresql`, `S3: s3-minio`, `Traefik: live`), KPIs, stage funnel, repos table |
| 2. Onboard New Repo | `0:07` | Creating **`orders-pricing-svc`** (`Java / Spring Boot 3.2`, location, description, LOC, size, read-only freeze) |
| 3. Repo Detail | `0:12` | Metadata header, freeze check/toggle, size/LOC breakdown, DB-backed `RUN-0005` |
| 4. Queued Run | `0:16` | Run header with `RUN-0005`, full UUID, commit SHA, 6-stage stepper, **`▶ Run Pipeline Now`** |
| 5. Build & Static Validation | `0:19` | All 4 gates (`RUST_ANYTHING_GATE`, `LEAN_ALLIUM`, `UNIT_BDD`, `SECURITY_QUALITY`) turning **`PASS`** |
| 6. MinIO Report Viewer | `0:23` | Clickable report URI opening live `report.json` straight from **`s3-minio`** |
| 7. Runtime Validation | `0:27` | `PERF_CONTRACT_DAST`, legacy JVM (`216 MB`) vs static Rust (`0.46 MB`), SBOM link, **`Approve GO`** |
| 8. Canary — 10% Rust | `0:31` | Live Traefik patch to `90/10%` + 40-req probe (`java-jvm: 36 | rust-static: 4`) |
| 9. Canary — 70% Rust | `0:36` | Live Traefik patch to `30/70%` + 40-req probe (`rust-static: 28 | java-jvm: 12`, **`p50: 8.97 ms`**) |
| 10. Feature Flags | `0:40` | Persisted PostgreSQL toggles controlling gates, shadowing, rollback, and agent mode |
| 11. Audit & Logs | `0:44` | Structured live pipeline log console capturing every step of the walkthrough |
| Closing | `0:48` | Summary metrics |
