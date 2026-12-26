# Current POC Gaps & Backlog

Honest tracking of what is **live today** in the local `k3d` + Podman POC vs. what is **stubbed, simulated, or deferred** for later iterations and AWS promotion.

---

## 1. Ingestion & Code Freeze (Stage 1)

| Item | Current State | Planned Fix |
|---|---|---|
| **Local repo access inside `k3d` pod** | `file:///path/to/repo` works when running `intake-api` on the host or in `tests/test_end_to_end.py`, but the `k3d` pod does not have a host directory mounted yet. | Mount a local `~/repos` directory (`hostPath` PVC) into `intake-api` *or* add a `.zip`/`.tar.gz` upload button in the Admin UI. |
| **GitHub API tarball & freeze check** | `GitHubRepoProvider` in [app.py](../services/intake-api/app.py) is a stub (`compute_snapshot()` raises `NotImplementedError`). | Implement `GET /repos/{owner}/{repo}/tarball/{ref}` and branch-protection / archive read-only check using a token from K8s Secrets / AWS Secrets Manager. |
| **Mock URL entries in UI** | `mock://` or `https://` URLs with `provider_type=LOCAL_MOCK` pack a placeholder `repo-meta.json` inside `repo.tar.gz` instead of downloading source code. | Replaced once host mount, zip upload, or `GitHubRepoProvider` is wired. |
| **Automated drift polling** | Freeze/SHA drift checks run on demand via `POST /api/v1/apps/{app_id}/freeze-check` or the UI **Check Freeze** button. | Add a periodic CronJob / EventBridge Scheduler poll checking remote HEAD SHAs against pinned runs. |

---

## 2. Workflow Orchestration & Conversion (Stage 2)

| Item | Current State | Planned Fix |
|---|---|---|
| **Step Functions Local wiring (ElasticMQ)** | `sfn-local` pod (`amazon/aws-stepfunctions-local`) is running in `platform` ns with [state-machine.asl.json](../schemas/state-machine.asl.json) mounted at `/etc/asl`, **but** executions are not auto-registered or triggered from `event-relay` yet, and there is no local SQS broker backing `arn:aws:states:::sqs:sendMessage*`. | **Backlog decision: add `ElasticMQ`** (lightweight SQS-compatible broker, ~150–200 MB RAM) with `--sqs-endpoint` passed to `sfn-local`, register the state machine on startup, and have `event-relay` / workers consume those queues and call `SendTaskSuccess` / `SendTaskFailure` — keeping the **exact same ASL JSON** unmodified between Local and AWS. |
| **`event-relay` → MinIO webhooks** | `event-relay` pod is running and accepts `POST /webhook/s3`, but `minio-init-buckets` (which runs `mc event add`) was removed when switching from archived `minio/mc` to `pgsty/minio`. | Configure bucket webhook notifications via `pgsty/minio` init script or lightweight S3 prefix poller. |
| **`job-dispatcher` K8s Job execution** | `dispatcher.py` builds valid K8s `Job` manifests (`ttlSecondsAfterFinished: 60`, Cargo cache PVC) and runs real subprocesses locally in tests, **but** the `4a–4d` container images are not yet built/imported into `k3d` or invoked from `sfn-local` callbacks. | Build `4a–4d` images in `bootstrap.sh`, submit `batch/v1` Jobs via in-cluster K8s API, and call `SendTaskSuccess` / `SendTaskFailure`. |
| **Admin UI `▶ Run Pipeline Now`** | Calls `POST /api/v1/runs/{run_id}/execute`, which writes real report JSONs into MinIO and updates Postgres, **but** runs simulated fixture checks inside `intake-api` instead of triggering `rustify-cli` + `4a–4d` pods. | Route `/execute` to `StartExecution` on `sfn-local` (or `job-dispatcher`). |
| **`rust-anything` full `go --agent` loop** | Verified locally via standalone `ollama_agent.py` (`llama3.1:8b`, 3 rounds / 22s, `VALIDATED`) and `rust-anything 6.4.0 analyze`, **not** yet invoked automatically from inside the `k3d` cluster. | Run `rustify-cli` worker against host Ollama (`http://host.k3d.internal:11434`) or AWS Transform service. |
| **Optional validation binaries** | `4a` Allium structural check, `4b` `cargo test` + BDD, `4c` `no-unsafe` AST check, and `4d` OpenAPI parity run today. `lean`, `zap-baseline.py`, `k6`, and `.NET` SDK are hooked but not installed locally. | Include inside dedicated `4a–4d` container images / CodeBuild projects. |

---

## 3. Staging, Rollout & AWS Promotion (Stages 3–4)

| Item | Current State | Planned Fix |
|---|---|---|
| **Argo Rollouts vs. direct Traefik patching** | Argo Rollouts controller + `AnalysisTemplate` are installed in `k3d`, while the live UI currently patches `TraefikService` weights directly via in-cluster RBAC. | Optionally switch `prod-sim` to an Argo `Rollout` CRD with automated Prometheus/VictoriaMetrics analysis rollback. |
| **Live 0% traffic shadowing** | Documented in spec/slides; Traefik currently performs weighted live splitting (`99/1%`, `10%`, `70%`, `100%`) without mirroring. | Add Traefik mirroring middleware or Envoy shadow cluster for 0%-impact response diffing. |
| **Real CI image build / Cosign signing** | `rust-quote-app:local` (`465 kB` static `musl` on `FROM scratch`) was built by `bootstrap.sh`; SBOM JSON in MinIO is a lightweight CycloneDX stub. | Add `cargo-cyclonedx` / Syft + Cosign (local) and AWS Signer (AWS) to the packaging Job. |
| **VictoriaMetrics scraping** | Pod is running in `rollout` ns (`:8428`), but sample Java/Rust apps do not yet expose `/metrics` Prometheus counters. | Instrument both sample apps with `/metrics` and add a scrape config for automated `AnalysisTemplate` checks. |
| **AWS IaC (EKS, Aurora, S3, ECR, ALB/Akamai)** | Architecture specs and diagrams complete (`without MSK` recommended and `with MSK` option). | Add Terraform / CDK modules after local POC sign-off. |
| **Auth / SSO on Admin Console** | Local dev runs without login; mock credentials (`minioadmin`, `rustify_local`) used inside cluster only. | Put behind OIDC/SSO (ALB Cognito/Okta) and AWS Secrets Manager in AWS. |
