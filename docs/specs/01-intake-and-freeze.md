# Spec 01 — Intake, Code Freeze & Versioning

## 1. Purpose

The Intake & Code Freeze layer gates every repository entering the Rustification Pipeline. It verifies reachability, captures portfolio/runtime inventory, enforces and audits read-only code freeze status, pins exact commit SHAs/tags, and uploads immutable source snapshots into the S3/MinIO landing zone.

---

## 2. `RepoProvider` Abstraction

To avoid coupling intake logic to GitHub during local simulation, all remote repo interactions go through a single interface:

```text
interface RepoProvider {
  checkReachability(repoUrl)           -> { reachable: bool, error?: string }
  checkReadOnlyStatus(repoUrl, branch) -> { isReadOnly: bool, reason: string }
  getHeadCommit(repoUrl, ref)          -> { sha: string, tag?: string }
  inspectMetadata(localPathOrRef)      -> { language, framework, runtimeVersion, loc, dependencyCount }
  downloadSnapshot(repoUrl, ref, dest) -> { archivePath: string, sha256: string }
}
```

| Implementation | Environment | Behavior |
|---|---|---|
| `LocalMockProvider` | Local (`k3d` + Podman) | Reads local reference repos; `isReadOnly` and `observed_sha` are controlled via Postgres/API so freeze violations and zero-day drift can be simulated deterministically. |
| `GitHubProvider` | AWS | Uses GitHub API (token from Secrets Manager) to verify access, check branch protection / repo archival status for `isReadOnly`, fetch exact commit SHA, and download tarball to S3 `/source`. |

---

## 3. Onboarding Pre-Flight Checklist

Before a migration run is allowed to start, `intake-api` must validate and persist:

1. **Ownership & Wave:** `app_id`, `name`, `owner_team`, `wave` (e.g., `wave-1`).
2. **Stack & Runtime Info:** `language` (`JAVA` | `DOTNET`), `framework` (e.g., `Spring Boot 3.2`, `ASP.NET Core 8`), `runtime_version` (e.g., `JDK 17`, `.NET 8.0`).
3. **Volume Details:** `loc` (lines of code), `dependency_count`.
4. **Reachability:** `is_reachable = true` verified via `RepoProvider.checkReachability`.
5. **Code Freeze Status:** `is_read_only = true` (or explicit `exception_ticket` recorded if `freeze_state = EXCEPTION_ONLY`).
6. **Immutable Snapshot:** Source archive uploaded to:
   - `s3://<bucket>/source/<app_id>/<source_tag>/repo.tar.gz` (intake drop)
   - `s3://<bucket>/origin/<app_id>/<source_tag>/repo.tar.gz` (immutable frozen snapshot + `manifest.json`)

---

## 4. Versioning & Tagging Convention

Aligned with the Enterprise Rustification Program standard:

| Tag Format | Meaning | Example |
|---|---|---|
| `vX.Y.Z` | Last pre-freeze version (source of truth) | `v1.2.0` |
| `vX.Y.Z-freeze` | Frozen version sent for rustification | `v1.2.0-freeze` |
| `vX.Y.Z-zdpN` | Zero-day / critical CVE patch after freeze | `v1.2.0-zdp1` |
| `vX.Y.Z-rsN` | Rustified release candidate / promoted version | `v1.2.0-rs1` |

---

## 5. Code Freeze, Exceptions & Drift Detection

| `freeze_state` | Meaning | Pipeline Allowed? |
|---|---|---|
| `UNFROZEN` | Writable repo; no freeze confirmed | No (blocked at intake) |
| `FROZEN` | Read-only / branch-protected; pinned SHA matches | Yes |
| `EXCEPTION_ONLY` | Zero-day patch exception ticket active | Yes (requires ticket ID) |
| `DRIFT_DETECTED` | Remote SHA changed after a run's pinned `source_commit_sha` | Flags alert; triggers **fresh full re-run** |

### Full Re-Run Policy (No Deltas)
- Every re-submission (e.g., after `v1.2.0-zdp1`) creates a **new `migration_runs` record** with `attempt_number = prev + 1` and `trigger_reason = 'ZERO_DAY_PATCH'` or `'UPSTREAM_CHANGE'`.
- Prior runs remain immutable for audit and comparison in the Admin Panel.
- Existing deltas are **never merged** into an in-flight Rust conversion.
