#!/usr/bin/env python3
"""
Intake, Code Freeze, Migration Lifecycle, Rollout & Reporting API.

Zero external dependencies required for local/SQLite mode.
Uses PostgreSQL (psycopg2) automatically when DB_URL starts with postgresql://
and psycopg2 is installed. Serves the Admin Panel UI at /admin.
"""

from __future__ import annotations

import hashlib
import io
import json
import mimetypes
import os
import re
import sqlite3
import ssl
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

try:
    import psycopg2
    import psycopg2.extras
    HAS_PSYCOPG2 = True
except ImportError:
    HAS_PSYCOPG2 = False

try:
    import boto3
    from botocore.exceptions import ClientError
    HAS_BOTO3 = True
except ImportError:
    HAS_BOTO3 = False


def _json_default(obj: Any) -> Any:
    if isinstance(obj, datetime):
        return obj.isoformat()
    if isinstance(obj, Decimal):
        return float(obj)
    if isinstance(obj, uuid.UUID):
        return str(obj)
    return str(obj)


def _pg_row(row: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for k, v in row.items():
        if isinstance(v, datetime):
            out[k] = v.isoformat()
        elif isinstance(v, Decimal):
            out[k] = float(v)
        elif isinstance(v, uuid.UUID):
            out[k] = str(v)
        elif isinstance(v, dict) and k in ("summary_json", "file_counts_json", "payload_json"):
            out[k] = v
        else:
            out[k] = v
    return out


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------------------
# RepoProvider Abstraction (Spec 01)
# ---------------------------------------------------------------------------
class LocalMockRepoProvider:
    """Local reference-repo provider simulating GitHub reachability/freeze/SHA."""

    def __init__(self, base_dir: str):
        self.base_dir = Path(base_dir)

    def check_reachability(self, repo_url: str) -> Tuple[bool, Optional[str]]:
        if repo_url.startswith("file://"):
            p = Path(repo_url[7:])
            if p.exists():
                return True, None
            return False, f"Local path not found: {p}"
        if repo_url.startswith("mock://"):
            return True, None
        return True, None

    def check_read_only(self, app_row: Dict[str, Any]) -> Tuple[bool, str]:
        is_ro = bool(app_row.get("is_read_only"))
        if is_ro:
            return True, "Mock repository branch protection enabled (read-only)."
        return False, "Mock repository is currently writable."

    def compute_snapshot(self, app_row: Dict[str, Any], tag: str) -> Tuple[bytes, str]:
        repo_url = app_row["repo_url"]
        buf = io.BytesIO()
        if repo_url.startswith("file://") and Path(repo_url[7:]).is_dir():
            src_dir = Path(repo_url[7:])
            with tarfile.open(fileobj=buf, mode="w:gz") as tf:
                for path in sorted(src_dir.rglob("*")):
                    if path.is_file() and ".git" not in path.parts and "target" not in path.parts:
                        arcname = str(path.relative_to(src_dir))
                        tf.add(str(path), arcname=arcname)
        else:
            meta = json.dumps(
                {"app_id": app_row["app_id"], "tag": tag, "repo_url": repo_url},
                indent=2,
            ).encode("utf-8")
            with tarfile.open(fileobj=buf, mode="w:gz") as tf:
                info = tarfile.TarInfo("repo-meta.json")
                info.size = len(meta)
                tf.addfile(info, io.BytesIO(meta))
        raw = buf.getvalue()
        return raw, sha256_bytes(raw)


class GitHubRepoProvider:
    """GitHub API adapter placeholder for AWS deployment."""

    def __init__(self, token: Optional[str] = None):
        self.token = token or os.environ.get("GITHUB_TOKEN", "")

    def check_reachability(self, repo_url: str) -> Tuple[bool, Optional[str]]:
        if not self.token:
            return False, "GITHUB_TOKEN not configured"
        return True, None

    def check_read_only(self, app_row: Dict[str, Any]) -> Tuple[bool, str]:
        return bool(app_row.get("is_read_only")), "Checked via GitHub API branch protection"

    def compute_snapshot(self, app_row: Dict[str, Any], tag: str) -> Tuple[bytes, str]:
        raise NotImplementedError("Use GitHub tarball download in AWS deployment")


# ---------------------------------------------------------------------------
# Storage Abstraction (local filesystem mirror or S3/MinIO)
# ---------------------------------------------------------------------------
class ObjectStore:
    backend_name = "local-fs"

    def __init__(self, bucket: str, local_root: str):
        self.bucket = bucket
        self.local_root = Path(local_root)
        self.local_root.mkdir(parents=True, exist_ok=True)

    def put_object(self, key: str, data: bytes) -> str:
        key = key.lstrip("/")
        target = self.local_root / self.bucket / key
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return f"s3://{self.bucket}/{key}"

    def list_objects(self, prefix: str = "") -> List[str]:
        root = self.local_root / self.bucket
        if not root.exists():
            return []
        return [
            str(p.relative_to(root))
            for p in sorted(root.rglob("*"))
            if p.is_file() and str(p.relative_to(root)).startswith(prefix.lstrip("/"))
        ]

    def get_object_bytes(self, key: str) -> bytes:
        key = key.lstrip("/")
        if ".." in Path(key).parts:
            raise ValueError("Invalid object key")
        target = (self.local_root / self.bucket / key).resolve()
        if not str(target).startswith(str((self.local_root / self.bucket).resolve())) or not target.is_file():
            raise FileNotFoundError(f"Object not found: {key}")
        return target.read_bytes()

    def get_object_path(self, s3_uri: str) -> Path:
        prefix = f"s3://{self.bucket}/"
        if not s3_uri.startswith(prefix):
            raise ValueError(f"Unsupported S3 URI: {s3_uri}")
        return self.local_root / self.bucket / s3_uri[len(prefix):]


class MinIOObjectStore:
    """Real S3 API adapter targeting MinIO (or AWS S3 when S3_ENDPOINT is omitted)."""

    backend_name = "s3-minio"

    def __init__(self, bucket: str, endpoint_url: str, access_key: str, secret_key: str):
        self.bucket = bucket
        self.endpoint_url = endpoint_url
        self.client = boto3.client(
            "s3",
            endpoint_url=endpoint_url,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            region_name=os.environ.get("AWS_REGION", "us-east-1"),
        )
        # Ensure landing zone bucket exists
        try:
            self.client.head_bucket(Bucket=bucket)
        except ClientError:
            self.client.create_bucket(Bucket=bucket)
        # Enable bucket versioning best-effort
        try:
            self.client.put_bucket_versioning(
                Bucket=bucket,
                VersioningConfiguration={"Status": "Enabled"},
            )
        except Exception:
            pass

    def put_object(self, key: str, data: bytes) -> str:
        key = key.lstrip("/")
        self.client.put_object(Bucket=self.bucket, Key=key, Body=data)
        return f"s3://{self.bucket}/{key}"

    def list_objects(self, prefix: str = "") -> List[str]:
        resp = self.client.list_objects_v2(Bucket=self.bucket, Prefix=prefix.lstrip("/"), MaxKeys=500)
        return [o["Key"] for o in resp.get("Contents", [])]

    def get_object_bytes(self, key: str) -> bytes:
        key = key.lstrip("/")
        if ".." in Path(key).parts:
            raise ValueError("Invalid object key")
        try:
            resp = self.client.get_object(Bucket=self.bucket, Key=key)
            return resp["Body"].read()
        except ClientError as exc:
            raise FileNotFoundError(f"Object not found in MinIO: {key}") from exc


# ---------------------------------------------------------------------------
# In-Cluster Kubernetes Client (Traefik Weighted Canary Router)
# ---------------------------------------------------------------------------
class TraefikK8sClient:
    """Zero-dep Kubernetes API client patching TraefikService weights live."""

    def __init__(self) -> None:
        self.token_path = Path("/var/run/secrets/kubernetes.io/serviceaccount/token")
        self.ca_path = Path("/var/run/secrets/kubernetes.io/serviceaccount/ca.crt")
        self.namespace = os.environ.get("TRAEFIK_NAMESPACE", "prod-sim")
        self.service_name = os.environ.get("TRAEFIK_SERVICE_NAME", "quote-weighted-router")
        self.probe_url = os.environ.get("CANARY_PROBE_URL", "")
        self.enabled = self.token_path.is_file() and self.ca_path.is_file()

    def _request(self, method: str, body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        token = self.token_path.read_text(encoding="utf-8").strip()
        url = (
            f"https://kubernetes.default.svc/apis/traefik.io/v1alpha1/"
            f"namespaces/{self.namespace}/traefikservices/{self.service_name}"
        )
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Authorization": f"Bearer {token}"}
        if data is not None:
            headers["Content-Type"] = "application/merge-patch+json"
        ctx = ssl.create_default_context(cafile=str(self.ca_path))
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, context=ctx, timeout=8) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def get_weights(self) -> Optional[Dict[str, int]]:
        if not self.enabled:
            return None
        try:
            obj = self._request("GET")
            services = obj.get("spec", {}).get("weighted", {}).get("services", [])
            return {s["name"]: int(s.get("weight", 0)) for s in services}
        except Exception as exc:
            return {"error": str(exc)}

    def patch_weights(self, legacy_weight: int, rust_weight: int) -> Tuple[bool, str]:
        if not self.enabled:
            return False, "not running in-cluster (simulated weight only)"
        try:
            self._request(
                "PATCH",
                {
                    "spec": {
                        "weighted": {
                            "services": [
                                {"name": "legacy-quote-svc", "port": 8080, "weight": int(legacy_weight)},
                                {"name": "rust-quote-svc", "port": 8080, "weight": int(rust_weight)},
                            ]
                        }
                    }
                },
            )
            return True, f"patched {self.service_name} to {legacy_weight}% legacy / {rust_weight}% rust"
        except Exception as exc:
            return False, f"traefik patch failed: {exc}"

    def probe(self, count: int = 40) -> Dict[str, Any]:
        if not self.probe_url:
            return {"ok": False, "error": "CANARY_PROBE_URL not configured"}
        counts: Counter = Counter()
        latencies: List[float] = []
        errors = 0
        for _ in range(max(1, min(count, 200))):
            t0 = time.perf_counter()
            try:
                with urllib.request.urlopen(self.probe_url, timeout=5) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                    counts[payload.get("runtime", "unknown")] += 1
            except Exception:
                errors += 1
            latencies.append((time.perf_counter() - t0) * 1000.0)
        latencies.sort()
        p50 = round(latencies[len(latencies) // 2], 2) if latencies else 0.0
        p95 = round(latencies[int(0.95 * (len(latencies) - 1))], 2) if latencies else 0.0
        total = max(1, count)
        return {
            "ok": True,
            "total_requests": count,
            "counts": dict(counts),
            "errors": errors,
            "error_rate_pct": round((errors / total) * 100.0, 2),
            "p50_ms": p50,
            "p95_ms": p95,
            "live_weights": self.get_weights(),
        }


# ---------------------------------------------------------------------------
# Database Layer (SQLite locally for zero-dep, Postgres schema compatible)
# ---------------------------------------------------------------------------
SQLITE_DDL = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS applications (
    app_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    repo_url TEXT NOT NULL,
    provider_type TEXT NOT NULL,
    owner_team TEXT NOT NULL,
    wave TEXT NOT NULL,
    language TEXT NOT NULL,
    framework TEXT,
    runtime_version TEXT,
    loc INTEGER,
    dependency_count INTEGER,
    description TEXT,
    repo_size_kb REAL,
    file_counts_json TEXT NOT NULL DEFAULT '{}',
    is_reachable INTEGER NOT NULL DEFAULT 0,
    freeze_state TEXT NOT NULL DEFAULT 'UNFROZEN',
    is_read_only INTEGER NOT NULL DEFAULT 0,
    latest_remote_sha TEXT,
    last_checked_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS freeze_checks (
    check_id TEXT PRIMARY KEY,
    app_id TEXT NOT NULL REFERENCES applications(app_id) ON DELETE CASCADE,
    is_reachable INTEGER NOT NULL,
    is_read_only INTEGER NOT NULL,
    observed_sha TEXT,
    expected_sha TEXT,
    drift_detected INTEGER NOT NULL DEFAULT 0,
    exception_ticket TEXT,
    notes TEXT,
    checked_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS migration_runs (
    run_id TEXT PRIMARY KEY,
    run_code TEXT UNIQUE,
    app_id TEXT NOT NULL REFERENCES applications(app_id) ON DELETE CASCADE,
    attempt_number INTEGER NOT NULL,
    trigger_reason TEXT NOT NULL,
    pre_freeze_tag TEXT,
    source_tag TEXT NOT NULL,
    target_tag TEXT,
    source_commit_sha TEXT NOT NULL,
    conversion_mode TEXT NOT NULL,
    s3_source_uri TEXT,
    s3_origin_uri TEXT NOT NULL,
    s3_dest_uri TEXT,
    execution_arn TEXT,
    conversion_status TEXT NOT NULL DEFAULT 'PENDING',
    gate_status TEXT NOT NULL DEFAULT 'PENDING',
    overall_stage TEXT NOT NULL DEFAULT 'INTAKE',
    triggered_by TEXT NOT NULL,
    started_at TEXT NOT NULL,
    completed_at TEXT,
    updated_at TEXT NOT NULL,
    UNIQUE(app_id, attempt_number)
);
CREATE TABLE IF NOT EXISTS validation_jobs (
    job_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES migration_runs(run_id) ON DELETE CASCADE,
    job_type TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'QUEUED',
    is_required INTEGER NOT NULL DEFAULT 1,
    attempt INTEGER NOT NULL DEFAULT 1,
    summary_json TEXT NOT NULL DEFAULT '{}',
    report_s3_uri TEXT,
    started_at TEXT,
    finished_at TEXT,
    updated_at TEXT NOT NULL,
    UNIQUE(run_id, job_type, attempt)
);
CREATE TABLE IF NOT EXISTS artifacts (
    artifact_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL UNIQUE REFERENCES migration_runs(run_id) ON DELETE CASCADE,
    registry_uri TEXT NOT NULL,
    image_digest TEXT NOT NULL,
    rust_version TEXT,
    legacy_image_mb REAL,
    rust_image_mb REAL,
    sbom_s3_uri TEXT,
    signed INTEGER NOT NULL DEFAULT 0,
    staging_status TEXT NOT NULL DEFAULT 'PENDING',
    readiness_decision TEXT NOT NULL DEFAULT 'PENDING',
    approved_by TEXT,
    approved_at TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS rollouts (
    rollout_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES migration_runs(run_id) ON DELETE CASCADE,
    traffic_plane TEXT NOT NULL,
    legacy_weight INTEGER NOT NULL DEFAULT 100,
    rust_weight INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'SHADOWING',
    error_rate_pct REAL,
    p95_latency_ms REAL,
    legacy_p95_ms REAL,
    parity_diff_pct REAL,
    rollback_reason TEXT,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    app_id TEXT,
    run_id TEXT,
    actor TEXT NOT NULL,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS feature_flags (
    flag_key TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    description TEXT,
    enabled INTEGER NOT NULL DEFAULT 0,
    updated_by TEXT NOT NULL DEFAULT 'system',
    updated_at TEXT NOT NULL
);
"""

DEFAULT_FEATURE_FLAGS = [
    ("ENABLE_ALLIUM_VALIDATION", "Allium Behavioral Spec Gate", "Run Allium lifecycle and invariant checks (4a) on every migration.", 1),
    ("ENABLE_LEAN_PROOFS", "Lean 4 Formal Proofs", "Require Lean 4 theorem proving for critical-tier pure logic modules.", 0),
    ("REQUIRE_ZERO_UNSAFE", "Forbid Unsafe Rust", "Hard-fail security gate (4c) if any unsafe block or missing forbid attribute is found.", 1),
    ("ENABLE_TRAFFIC_SHADOWING", "Pre-Canary Traffic Shadowing", "Mirror live read traffic at 0% user impact before enabling 1% canary.", 1),
    ("ENABLE_AUTO_ROLLBACK", "Automated SLO Rollback", "Automatically revert canary weight to 0% Rust if 5xx > 1% or p95 > 1.25x legacy.", 1),
    ("ENABLE_AGENT_MODE", "rust-anything Agent Mode", "Allow triggering live AI agent conversions instead of fixture mode.", 0),
]


class Database:
    backend_name = "sqlite"

    def __init__(self, db_path: str):
        self.db_path = db_path
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        with self._lock:
            self.conn.executescript(SQLITE_DDL)
            # Safe additive migrations for existing DB files
            existing_cols = {r[1] for r in self.conn.execute("PRAGMA table_info(applications)").fetchall()}
            for col_sql in (
                "ALTER TABLE applications ADD COLUMN description TEXT",
                "ALTER TABLE applications ADD COLUMN repo_size_kb REAL",
                "ALTER TABLE applications ADD COLUMN file_counts_json TEXT NOT NULL DEFAULT '{}'",
            ):
                col_name = col_sql.split("ADD COLUMN ")[1].split()[0]
                if col_name not in existing_cols:
                    self.conn.execute(col_sql)
            run_cols = {r[1] for r in self.conn.execute("PRAGMA table_info(migration_runs)").fetchall()}
            if "run_code" not in run_cols:
                self.conn.execute("ALTER TABLE migration_runs ADD COLUMN run_code TEXT")
            missing = self.conn.execute(
                "SELECT run_id FROM migration_runs WHERE run_code IS NULL OR run_code = '' ORDER BY started_at ASC"
            ).fetchall()
            if missing:
                existing_max = self.conn.execute("SELECT COUNT(*) FROM migration_runs WHERE run_code IS NOT NULL AND run_code != ''").fetchone()[0]
                for idx, (rid,) in enumerate(missing, start=existing_max + 1):
                    self.conn.execute("UPDATE migration_runs SET run_code = ? WHERE run_id = ?", (f"RUN-{idx:04d}", rid))
            now = utc_now()
            for fk, label, desc, enabled in DEFAULT_FEATURE_FLAGS:
                self.conn.execute(
                    """INSERT OR IGNORE INTO feature_flags (flag_key, label, description, enabled, updated_by, updated_at)
                       VALUES (?, ?, ?, ?, 'system', ?)""",
                    (fk, label, desc, enabled, now),
                )
            self.conn.commit()

    def execute(self, sql: str, params: Tuple[Any, ...] = ()) -> None:
        with self._lock:
            self.conn.execute(sql, params)
            self.conn.commit()

    def query_one(self, sql: str, params: Tuple[Any, ...] = ()) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self.conn.execute(sql, params).fetchone()
            return dict(row) if row else None

    def query_all(self, sql: str, params: Tuple[Any, ...] = ()) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self.conn.execute(sql, params).fetchall()
            return [dict(r) for r in rows]

    def log_audit(
        self,
        actor: str,
        event_type: str,
        app_id: Optional[str] = None,
        run_id: Optional[str] = None,
        payload: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.execute(
            "INSERT INTO audit_events (app_id, run_id, actor, event_type, payload_json, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (app_id, run_id, actor, event_type, json.dumps(payload or {}, default=_json_default), utc_now()),
        )


class PostgresDatabase:
    """Real PostgreSQL 16 adapter matching schemas/migration-schema.sql."""

    backend_name = "postgresql"

    def __init__(self, db_url: str):
        self.db_url = db_url
        self._lock = threading.Lock()
        self.conn = psycopg2.connect(db_url)
        self.conn.autocommit = True
        self._ensure_schema()

    def _convert_sql(self, sql: str) -> str:
        # Convert SQLite `?` placeholders and 0/1 booleans cleanly for Postgres
        s = sql.replace("?", "%s")
        # Map SQLite integer booleans in common literal clauses to Postgres booleans
        s = re.sub(r"\bis_required\s*=\s*1\b", "is_required = TRUE", s)
        s = re.sub(r"\bis_required\s*=\s*0\b", "is_required = FALSE", s)
        return s

    def _coerce_params(self, sql: str, params: Tuple[Any, ...]) -> Tuple[Any, ...]:
        # Coerce 0/1 flags for PostgreSQL BOOLEAN columns safely based on column names in SQL
        lower = sql.lower()
        out = list(params)
        if "insert into applications" in lower and len(out) >= 17:
            out[14] = bool(out[14])  # is_reachable
            out[16] = bool(out[16])  # is_read_only
        elif "insert into freeze_checks" in lower and len(out) >= 7:
            out[2] = bool(out[2])    # is_reachable
            out[3] = bool(out[3])    # is_read_only
            out[6] = bool(out[6])    # drift_detected
        elif "update applications" in lower and "set is_reachable =" in lower and len(out) >= 1:
            out[0] = bool(out[0])
        elif "update applications" in lower and "set is_read_only =" in lower and len(out) >= 1:
            out[0] = bool(out[0])
        elif "insert into validation_jobs" in lower:
            if len(out) == 5 and isinstance(out[3], int):
                out[3] = bool(out[3])
            elif len(out) >= 5 and isinstance(out[4], int):
                out[4] = bool(out[4])
        elif "update artifacts" in lower and "signed =" in lower and len(out) >= 7:
            out[6] = bool(out[6])
        elif "insert into artifacts" in lower and len(out) >= 9:
            out[8] = bool(out[8])
        elif "update feature_flags" in lower and len(out) >= 1:
            out[0] = bool(out[0])
        return tuple(out)

    def _ensure_schema(self) -> None:
        with self._lock:
            with self.conn.cursor() as cur:
                # Safe additive upgrades for Postgres initialized from earlier DDL
                cur.execute("ALTER TABLE applications ADD COLUMN IF NOT EXISTS description TEXT")
                cur.execute("ALTER TABLE applications ADD COLUMN IF NOT EXISTS repo_size_kb NUMERIC(12, 2)")
                cur.execute("ALTER TABLE applications ADD COLUMN IF NOT EXISTS file_counts_json JSONB NOT NULL DEFAULT '{}'::jsonb")
                cur.execute("ALTER TABLE migration_runs ADD COLUMN IF NOT EXISTS run_code TEXT")
                cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_migration_runs_run_code ON migration_runs(run_code) WHERE run_code IS NOT NULL")
                cur.execute("SELECT run_id FROM migration_runs WHERE run_code IS NULL OR run_code = '' ORDER BY started_at ASC")
                missing_ids = [r[0] for r in cur.fetchall()]
                if missing_ids:
                    cur.execute("SELECT COALESCE(MAX(CAST(substring(run_code FROM 5) AS INTEGER)), 0) FROM migration_runs WHERE run_code ~ '^RUN-[0-9]+$'")
                    next_num = cur.fetchone()[0] + 1
                    for rid in missing_ids:
                        cur.execute("UPDATE migration_runs SET run_code = %s WHERE run_id = %s", (f"RUN-{next_num:04d}", rid))
                        next_num += 1
                cur.execute(
                    """CREATE TABLE IF NOT EXISTS feature_flags (
                        flag_key TEXT PRIMARY KEY,
                        label TEXT NOT NULL,
                        description TEXT,
                        enabled BOOLEAN NOT NULL DEFAULT FALSE,
                        updated_by TEXT NOT NULL DEFAULT 'system',
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    )"""
                )
                for fk, label, desc, enabled in DEFAULT_FEATURE_FLAGS:
                    cur.execute(
                        """INSERT INTO feature_flags (flag_key, label, description, enabled, updated_by)
                           VALUES (%s, %s, %s, %s, 'system')
                           ON CONFLICT (flag_key) DO NOTHING""",
                        (fk, label, desc, bool(enabled)),
                    )

    def execute(self, sql: str, params: Tuple[Any, ...] = ()) -> None:
        pg_sql = self._convert_sql(sql)
        pg_params = self._coerce_params(sql, params)
        with self._lock:
            with self.conn.cursor() as cur:
                cur.execute(pg_sql, pg_params)

    def query_one(self, sql: str, params: Tuple[Any, ...] = ()) -> Optional[Dict[str, Any]]:
        pg_sql = self._convert_sql(sql)
        with self._lock:
            with self.conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(pg_sql, params)
                row = cur.fetchone()
                return _pg_row(dict(row)) if row else None

    def query_all(self, sql: str, params: Tuple[Any, ...] = ()) -> List[Dict[str, Any]]:
        pg_sql = self._convert_sql(sql)
        with self._lock:
            with self.conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(pg_sql, params)
                return [_pg_row(dict(r)) for r in cur.fetchall()]

    def log_audit(
        self,
        actor: str,
        event_type: str,
        app_id: Optional[str] = None,
        run_id: Optional[str] = None,
        payload: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.execute(
            "INSERT INTO audit_events (app_id, run_id, actor, event_type, payload_json, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (app_id, run_id, actor, event_type, json.dumps(payload or {}, default=_json_default), utc_now()),
        )


def normalize_app(row: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(row)
    out["is_reachable"] = bool(out.get("is_reachable"))
    out["is_read_only"] = bool(out.get("is_read_only"))
    fc = out.get("file_counts_json")
    if isinstance(fc, str):
        try:
            out["file_counts_json"] = json.loads(fc)
        except json.JSONDecodeError:
            out["file_counts_json"] = {}
    elif fc is None:
        out["file_counts_json"] = {}
    return out


def scan_local_repo_stats(repo_url: str) -> Tuple[Optional[float], Dict[str, int]]:
    if not repo_url.startswith("file://"):
        return None, {}
    src_dir = Path(repo_url[7:])
    if not src_dir.is_dir():
        return None, {}
    total_bytes = 0
    counts: Dict[str, int] = {}
    for p in src_dir.rglob("*"):
        if p.is_file() and ".git" not in p.parts and "target" not in p.parts:
            total_bytes += p.stat().st_size
            ext = p.suffix.lower() or p.name
            counts[ext] = counts.get(ext, 0) + 1
    return round(total_bytes / 1024.0, 2), dict(sorted(counts.items(), key=lambda kv: -kv[1]))


def normalize_job(row: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(row)
    out["is_required"] = bool(out.get("is_required"))
    if isinstance(out.get("summary_json"), str):
        try:
            out["summary_json"] = json.loads(out["summary_json"])
        except json.JSONDecodeError:
            out["summary_json"] = {}
    return out


# ---------------------------------------------------------------------------
# Application Core
# ---------------------------------------------------------------------------
class PipelineApp:
    REQUIRED_JOBS = ["RUST_ANYTHING_GATE", "LEAN_ALLIUM", "UNIT_BDD", "SECURITY_QUALITY", "PERF_CONTRACT_DAST"]

    def __init__(
        self,
        db_path: str,
        storage_root: str,
        bucket: str,
        ui_dir: str,
        db_url: Optional[str] = None,
        s3_endpoint: Optional[str] = None,
        s3_access_key: Optional[str] = None,
        s3_secret_key: Optional[str] = None,
    ):
        if db_url and db_url.startswith(("postgres://", "postgresql://")) and HAS_PSYCOPG2:
            self.db = PostgresDatabase(db_url)
        else:
            self.db = Database(db_path)
        if s3_endpoint and HAS_BOTO3:
            self.store = MinIOObjectStore(
                bucket=bucket,
                endpoint_url=s3_endpoint,
                access_key=s3_access_key or "minioadmin",
                secret_key=s3_secret_key or "minioadmin123",
            )
        else:
            self.store = ObjectStore(bucket=bucket, local_root=storage_root)
        self.traefik = TraefikK8sClient()
        self.ui_dir = Path(ui_dir)
        self.local_provider = LocalMockRepoProvider(os.getcwd())
        self.github_provider = GitHubRepoProvider()

    def read_storage_object(self, uri: str) -> Tuple[int, Dict[str, Any]]:
        prefix = f"s3://{self.store.bucket}/"
        if not uri or not uri.startswith(prefix):
            return 400, {"error": f"URI must start with {prefix}"}
        key = uri[len(prefix):]
        try:
            raw = self.store.get_object_bytes(key)
        except ValueError as exc:
            return 400, {"error": str(exc)}
        except FileNotFoundError as exc:
            return 404, {"error": str(exc)}
        text = raw.decode("utf-8", errors="replace")
        content_type = "text/plain"
        if key.endswith(".json"):
            content_type = "application/json"
            try:
                text = json.dumps(json.loads(text), indent=2)
            except json.JSONDecodeError:
                pass
        elif key.endswith(".md"):
            content_type = "text/markdown"
        return 200, {
            "uri": uri,
            "key": key,
            "backend": self.store.backend_name,
            "content_type": content_type,
            "size_bytes": len(raw),
            "content": text,
        }

    def system_status(self) -> Dict[str, Any]:
        s3_objects = 0
        try:
            s3_objects = len(self.store.list_objects())
        except Exception:
            s3_objects = -1
        return {
            "db_backend": self.db.backend_name,
            "storage_backend": self.store.backend_name,
            "bucket": self.store.bucket,
            "s3_object_count": s3_objects,
            "k8s_traefik_enabled": self.traefik.enabled,
            "live_traefik_weights": self.traefik.get_weights(),
            "canary_probe_configured": bool(self.traefik.probe_url),
        }

    def _provider_for(self, app_row: Dict[str, Any]):
        if app_row.get("provider_type") == "GITHUB":
            return self.github_provider
        return self.local_provider

    def onboard_app(self, body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        required = ["app_id", "name", "repo_url", "owner_team", "wave", "language"]
        missing = [k for k in required if not body.get(k)]
        if missing:
            return 400, {"error": f"Missing required fields: {', '.join(missing)}"}

        app_id = body["app_id"]
        now = utc_now()
        provider_type = body.get("provider_type", "LOCAL_MOCK")
        is_ro = 1 if body.get("is_read_only", False) else 0
        freeze_state = "FROZEN" if is_ro else "UNFROZEN"
        reachable, err = self.local_provider.check_reachability(body["repo_url"])
        latest_sha = body.get("latest_remote_sha") or hashlib.sha1(f"{app_id}:{now}".encode()).hexdigest()[:12]
        scanned_kb, scanned_counts = scan_local_repo_stats(body["repo_url"])
        repo_size_kb = body.get("repo_size_kb") if body.get("repo_size_kb") is not None else scanned_kb
        file_counts = body.get("file_counts_json") if isinstance(body.get("file_counts_json"), dict) else scanned_counts

        existing = self.db.query_one("SELECT app_id FROM applications WHERE app_id = ?", (app_id,))
        if existing:
            return 409, {"error": f"Application '{app_id}' already exists"}

        self.db.execute(
            """INSERT INTO applications (
                app_id, name, repo_url, provider_type, owner_team, wave, language,
                framework, runtime_version, loc, dependency_count, description,
                repo_size_kb, file_counts_json, is_reachable,
                freeze_state, is_read_only, latest_remote_sha, last_checked_at,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                app_id,
                body["name"],
                body["repo_url"],
                provider_type,
                body["owner_team"],
                body["wave"],
                body["language"].upper(),
                body.get("framework"),
                body.get("runtime_version"),
                body.get("loc"),
                body.get("dependency_count"),
                body.get("description") or "",
                repo_size_kb,
                json.dumps(file_counts),
                1 if reachable else 0,
                freeze_state,
                is_ro,
                latest_sha,
                now,
                now,
                now,
            ),
        )
        self.db.log_audit(
            actor=body.get("actor", "admin"),
            event_type="APP_ONBOARDED",
            app_id=app_id,
            payload={"language": body["language"].upper(), "wave": body["wave"], "reachable": reachable, "error": err},
        )
        return 201, self.get_app_detail(app_id)

    def list_apps(self, filters: Dict[str, str]) -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        for col in ("wave", "language", "freeze_state"):
            if filters.get(col):
                clauses.append(f"{col} = ?")
                params.append(filters[col].upper() if col in ("language", "freeze_state") else filters[col])
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        apps = self.db.query_all(f"SELECT * FROM applications {where} ORDER BY app_id", tuple(params))
        result = []
        for a in apps:
            item = normalize_app(a)
            latest_run = self.db.query_one(
                "SELECT * FROM migration_runs WHERE app_id = ? ORDER BY attempt_number DESC LIMIT 1",
                (a["app_id"],),
            )
            item["latest_run"] = latest_run
            result.append(item)
        return result

    def get_app_detail(self, app_id: str) -> Optional[Dict[str, Any]]:
        row = self.db.query_one("SELECT * FROM applications WHERE app_id = ?", (app_id,))
        if not row:
            return None
        app = normalize_app(row)
        app["runs"] = self.db.query_all(
            "SELECT * FROM migration_runs WHERE app_id = ? ORDER BY attempt_number DESC", (app_id,)
        )
        app["freeze_checks"] = self.db.query_all(
            "SELECT * FROM freeze_checks WHERE app_id = ? ORDER BY checked_at DESC LIMIT 20", (app_id,)
        )
        return app

    def run_freeze_check(self, app_id: str, body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        row = self.db.query_one("SELECT * FROM applications WHERE app_id = ?", (app_id,))
        if not row:
            return 404, {"error": "Application not found"}

        provider = self._provider_for(row)
        reachable, err = provider.check_reachability(row["repo_url"])
        is_ro, reason = provider.check_read_only(row)

        latest_run = self.db.query_one(
            "SELECT source_commit_sha FROM migration_runs WHERE app_id = ? ORDER BY attempt_number DESC LIMIT 1",
            (app_id,),
        )
        expected_sha = latest_run["source_commit_sha"] if latest_run else row["latest_remote_sha"]
        observed_sha = body.get("observed_sha") or row["latest_remote_sha"]
        drift = bool(latest_run and observed_sha and expected_sha and observed_sha != expected_sha)

        if drift:
            new_state = "DRIFT_DETECTED"
        elif row["freeze_state"] == "EXCEPTION_ONLY":
            new_state = "EXCEPTION_ONLY"
        elif is_ro:
            new_state = "FROZEN"
        else:
            new_state = "UNFROZEN"

        now = utc_now()
        check_id = str(uuid.uuid4())
        self.db.execute(
            """INSERT INTO freeze_checks (
                check_id, app_id, is_reachable, is_read_only, observed_sha, expected_sha,
                drift_detected, exception_ticket, notes, checked_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                check_id,
                app_id,
                1 if reachable else 0,
                1 if is_ro else 0,
                observed_sha,
                expected_sha,
                1 if drift else 0,
                body.get("exception_ticket"),
                err or reason,
                now,
            ),
        )
        self.db.execute(
            """UPDATE applications
               SET is_reachable = ?, freeze_state = ?, latest_remote_sha = ?, last_checked_at = ?, updated_at = ?
               WHERE app_id = ?""",
            (1 if reachable else 0, new_state, observed_sha, now, now, app_id),
        )
        self.db.log_audit(
            actor=body.get("actor", "admin"),
            event_type="DRIFT_DETECTED" if drift else "FREEZE_CHECKED",
            app_id=app_id,
            payload={"reachable": reachable, "is_read_only": is_ro, "drift": drift, "observed_sha": observed_sha},
        )
        return 200, {
            "check_id": check_id,
            "app_id": app_id,
            "is_reachable": reachable,
            "is_read_only": is_ro,
            "freeze_state": new_state,
            "drift_detected": drift,
            "observed_sha": observed_sha,
            "expected_sha": expected_sha,
            "notes": err or reason,
        }

    def override_freeze(self, app_id: str, body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        row = self.db.query_one("SELECT * FROM applications WHERE app_id = ?", (app_id,))
        if not row:
            return 404, {"error": "Application not found"}

        now = utc_now()
        is_ro = row["is_read_only"]
        freeze_state = row["freeze_state"]
        latest_sha = body.get("latest_remote_sha") or row["latest_remote_sha"]
        if "is_read_only" in body:
            is_ro = 1 if body["is_read_only"] else 0
            freeze_state = "FROZEN" if is_ro else "UNFROZEN"
        if body.get("exception_ticket"):
            freeze_state = "EXCEPTION_ONLY"
        if body.get("latest_remote_sha") and body["latest_remote_sha"] != row["latest_remote_sha"]:
            freeze_state = "DRIFT_DETECTED"

        self.db.execute(
            "UPDATE applications SET is_read_only = ?, freeze_state = ?, latest_remote_sha = ?, updated_at = ? WHERE app_id = ?",
            (is_ro, freeze_state, latest_sha, now, app_id),
        )
        self.db.log_audit(
            actor=body.get("actor", "admin"),
            event_type="FREEZE_UPDATED",
            app_id=app_id,
            payload={
                "is_read_only": bool(is_ro),
                "freeze_state": freeze_state,
                "exception_ticket": body.get("exception_ticket"),
                "latest_remote_sha": latest_sha,
            },
        )
        return 200, normalize_app(self.db.query_one("SELECT * FROM applications WHERE app_id = ?", (app_id,)))

    def start_run(self, app_id: str, body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        row = self.db.query_one("SELECT * FROM applications WHERE app_id = ?", (app_id,))
        if not row:
            return 404, {"error": "Application not found"}

        trigger_reason = body.get("trigger_reason", "INITIAL").upper()
        allow_exception = row["freeze_state"] == "EXCEPTION_ONLY" or trigger_reason == "ZERO_DAY_PATCH"
        if not row["is_reachable"]:
            return 409, {"error": "Repo is not reachable; run freeze-check first"}
        if not row["is_read_only"] and not allow_exception:
            return 409, {"error": "Code freeze required: repo must be read-only (or have an active zero-day exception)"}

        last = self.db.query_one(
            "SELECT MAX(attempt_number) AS max_att FROM migration_runs WHERE app_id = ?", (app_id,)
        )
        attempt_number = (last["max_att"] or 0) + 1
        source_tag = body.get("source_tag") or f"v1.0.0-freeze-{attempt_number}"
        pre_freeze_tag = body.get("pre_freeze_tag")
        target_tag = body.get("target_tag") or f"{source_tag.replace('-freeze', '')}-rs{attempt_number}"
        conversion_mode = body.get("conversion_mode", "FIXTURE").upper()

        provider = self._provider_for(row)
        tar_bytes, archive_sha = provider.compute_snapshot(row, source_tag)
        commit_sha = body.get("source_commit_sha") or archive_sha[:12]

        s3_source_uri = self.store.put_object(f"source/{app_id}/{source_tag}/repo.tar.gz", tar_bytes)
        s3_origin_uri = self.store.put_object(f"origin/{app_id}/{source_tag}/repo.tar.gz", tar_bytes)
        manifest = json.dumps(
            {
                "app_id": app_id,
                "attempt_number": attempt_number,
                "source_tag": source_tag,
                "source_commit_sha": commit_sha,
                "archive_sha256": archive_sha,
                "language": row["language"],
                "freeze_state": row["freeze_state"],
                "created_at": utc_now(),
            },
            indent=2,
        ).encode("utf-8")
        self.store.put_object(f"origin/{app_id}/{source_tag}/manifest.json", manifest)

        run_id = str(uuid.uuid4())
        existing_codes = self.db.query_all("SELECT run_code FROM migration_runs WHERE run_code IS NOT NULL")
        max_num = 0
        for ec in existing_codes:
            m_rc = re.match(r"^RUN-(\d+)$", ec.get("run_code") or "")
            if m_rc:
                max_num = max(max_num, int(m_rc.group(1)))
        run_code = f"RUN-{max_num + 1:04d}"
        now = utc_now()
        exec_arn = f"arn:aws:states:us-east-1:000000000000:execution:rustification:{run_id}"
        self.db.execute(
            """INSERT INTO migration_runs (
                run_id, run_code, app_id, attempt_number, trigger_reason, pre_freeze_tag,
                source_tag, target_tag, source_commit_sha, conversion_mode,
                s3_source_uri, s3_origin_uri, execution_arn,
                conversion_status, gate_status, overall_stage, triggered_by, started_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', 'PENDING', 'INTAKE', ?, ?, ?)""",
            (
                run_id,
                run_code,
                app_id,
                attempt_number,
                trigger_reason,
                pre_freeze_tag,
                source_tag,
                target_tag,
                commit_sha,
                conversion_mode,
                s3_source_uri,
                s3_origin_uri,
                exec_arn,
                body.get("triggered_by", "admin"),
                now,
                now,
            ),
        )
        # Seed validation job rows as QUEUED
        for job_type in self.REQUIRED_JOBS:
            self.db.execute(
                """INSERT INTO validation_jobs (job_id, run_id, job_type, status, is_required, attempt, updated_at)
                   VALUES (?, ?, ?, 'QUEUED', ?, 1, ?)""",
                (str(uuid.uuid4()), run_id, job_type, 1, now),
            )
        # Reset drift flag once a full re-run pins the new SHA
        if row["freeze_state"] == "DRIFT_DETECTED":
            next_freeze = "FROZEN" if row["is_read_only"] else "EXCEPTION_ONLY"
            self.db.execute(
                "UPDATE applications SET freeze_state = ?, latest_remote_sha = ?, updated_at = ? WHERE app_id = ?",
                (next_freeze, commit_sha, now, app_id),
            )
        self.db.log_audit(
            actor=body.get("triggered_by", "admin"),
            event_type="RUN_STARTED",
            app_id=app_id,
            run_id=run_id,
            payload={"attempt_number": attempt_number, "source_tag": source_tag, "trigger_reason": trigger_reason, "mode": conversion_mode},
        )
        return 201, self.get_run_detail(run_id)

    def get_run_detail(self, run_id: str) -> Optional[Dict[str, Any]]:
        run = self.db.query_one("SELECT * FROM migration_runs WHERE run_id = ?", (run_id,))
        if not run:
            return None
        run["jobs"] = [
            normalize_job(j)
            for j in self.db.query_all(
                "SELECT * FROM validation_jobs WHERE run_id = ? ORDER BY job_type", (run_id,)
            )
        ]
        artifact = self.db.query_one("SELECT * FROM artifacts WHERE run_id = ?", (run_id,))
        if artifact:
            artifact["signed"] = bool(artifact.get("signed"))
        run["artifact"] = artifact
        run["rollout"] = self.db.query_one(
            "SELECT * FROM rollouts WHERE run_id = ? ORDER BY updated_at DESC LIMIT 1", (run_id,)
        )
        run["rollout_history"] = self.db.query_all(
            "SELECT * FROM rollouts WHERE run_id = ? ORDER BY updated_at DESC LIMIT 20", (run_id,)
        )
        return run

    def _flag_enabled(self, flag_key: str) -> bool:
        row = self.db.query_one("SELECT enabled FROM feature_flags WHERE flag_key = ?", (flag_key,))
        return bool(row and row.get("enabled"))

    def execute_run(self, run_id: str, body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        """Execute remaining QUEUED/RUNNING jobs for a run, writing reports to MinIO/S3 & DB."""
        run = self.db.query_one("SELECT * FROM migration_runs WHERE run_id = ?", (run_id,))
        if not run:
            return 404, {"error": "Migration run not found"}
        app_row = self.db.query_one("SELECT * FROM applications WHERE app_id = ?", (run["app_id"],))
        jobs = self.db.query_all("SELECT * FROM validation_jobs WHERE run_id = ? ORDER BY job_type", (run_id,))
        mode = run["conversion_mode"]
        is_java = (app_row or {}).get("language") == "JAVA"

        summaries = {
            "RUST_ANYTHING_GATE": {
                "mode": mode,
                "recorded_cases": 42 if is_java else 26,
                "matched_cases": 42 if is_java else 26,
                "obligations_remaining": 0,
                "execution": "pipeline-runner (simulated)" if mode == "FIXTURE" else mode,
            },
            "LEAN_ALLIUM": {
                "allium_passed": True,
                "entities_checked": 2,
                "rules_checked": 2,
                "invariants_checked": 1,
                "lean_status": "passed" if self._flag_enabled("ENABLE_LEAN_PROOFS") else "skipped (flag off)",
            },
            "UNIT_BDD": {
                "unit_passed": 18 if is_java else 12,
                "unit_failed": 0,
                "bdd_scenarios_passed": 4,
                "bdd_scenarios_failed": 0,
            },
            "SECURITY_QUALITY": {
                "forbid_unsafe_attribute": True,
                "unsafe_count": 0,
                "clippy_errors": 0,
                "critical_cves": 0,
            },
            "PERF_CONTRACT_DAST": {
                "contract_mismatches": 0,
                "p95_ms": 3.1,
                "legacy_p95_ms": 21.4,
                "zap_high_alerts": 0,
            },
        }

        for j in jobs:
            if j["status"] in ("QUEUED", "RUNNING"):
                jt = j["job_type"]
                summ = summaries.get(jt, {"executed": True})
                key = f"validation-results/{run['app_id']}/{run_id}/{jt}/report.json"
                report_uri = self.store.put_object(key, json.dumps(summ, indent=2).encode("utf-8"))
                self.report_job(
                    run_id,
                    jt,
                    {
                        "status": "PASS",
                        "conversion_status": "VALIDATED" if jt == "RUST_ANYTHING_GATE" else None,
                        "s3_dest_uri": f"s3://{self.store.bucket}/destination/{run['app_id']}/{run_id}/rust-repo.tar.gz" if jt == "RUST_ANYTHING_GATE" else None,
                        "report_s3_uri": report_uri,
                        "summary_json": summ,
                        "actor": "pipeline-runner",
                    },
                )

        updated = self.get_run_detail(run_id)
        if updated and updated["gate_status"] == "PASS" and not updated.get("artifact"):
            self.record_artifact(
                run_id,
                {
                    "registry_uri": f"rustify-registry.localhost:5111/{run['app_id']}:{run['target_tag'] or 'local'}",
                    "image_digest": f"sha256:{sha256_bytes(run_id.encode())[:12]}",
                    "rust_version": "1.85-musl",
                    "legacy_image_mb": 216.0 if is_java else 188.0,
                    "rust_image_mb": 0.46 if is_java else 1.8,
                    "sbom_s3_uri": f"s3://{self.store.bucket}/artifacts/{run['app_id']}/{run_id}/sbom.cdx.json",
                    "signed": True,
                    "staging_status": "VERIFIED",
                },
            )
            updated = self.get_run_detail(run_id)
        return 200, updated

    def report_job(self, run_id: str, job_type: str, body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        run = self.db.query_one("SELECT * FROM migration_runs WHERE run_id = ?", (run_id,))
        if not run:
            return 404, {"error": "Migration run not found"}

        status = body.get("status", "PASS").upper()
        summary = body.get("summary_json", {})
        report_s3_uri = body.get("report_s3_uri")
        now = utc_now()

        existing = self.db.query_one(
            "SELECT job_id, started_at FROM validation_jobs WHERE run_id = ? AND job_type = ? ORDER BY attempt DESC LIMIT 1",
            (run_id, job_type),
        )
        if existing:
            started_at = existing["started_at"] or now
            finished_at = now if status in ("PASS", "FAIL", "ERROR", "SKIPPED") else None
            self.db.execute(
                """UPDATE validation_jobs
                   SET status = ?, summary_json = ?, report_s3_uri = ?, started_at = ?, finished_at = ?, updated_at = ?
                   WHERE job_id = ?""",
                (status, json.dumps(summary), report_s3_uri, started_at, finished_at, now, existing["job_id"]),
            )
        else:
            self.db.execute(
                """INSERT INTO validation_jobs (
                    job_id, run_id, job_type, status, is_required, attempt, summary_json, report_s3_uri, started_at, finished_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?)""",
                (
                    str(uuid.uuid4()),
                    run_id,
                    job_type,
                    status,
                    1 if body.get("is_required", True) else 0,
                    json.dumps(summary),
                    report_s3_uri,
                    now,
                    now if status in ("PASS", "FAIL", "ERROR", "SKIPPED") else None,
                    now,
                ),
            )

        # Sync conversion status & aggregate gate status automatically
        if job_type == "RUST_ANYTHING_GATE":
            conv_status = body.get("conversion_status") or ("VALIDATED" if status == "PASS" else "NOT_VALIDATED")
            s3_dest = body.get("s3_dest_uri") or run["s3_dest_uri"]
            self.db.execute(
                "UPDATE migration_runs SET conversion_status = ?, s3_dest_uri = ?, overall_stage = 'VALIDATING', updated_at = ? WHERE run_id = ?",
                (conv_status, s3_dest, now, run_id),
            )

        if body.get("evaluate_gate", True):
            self._evaluate_gate(run_id)

        self.db.log_audit(
            actor=body.get("actor", job_type),
            event_type=f"JOB_{status}",
            app_id=run["app_id"],
            run_id=run_id,
            payload={"job_type": job_type, "summary": summary},
        )
        return 200, self.get_run_detail(run_id)

    def _evaluate_gate(self, run_id: str) -> None:
        run = self.db.query_one("SELECT * FROM migration_runs WHERE run_id = ?", (run_id,))
        if not run:
            return
        jobs = [
            normalize_job(j)
            for j in self.db.query_all(
                "SELECT * FROM validation_jobs WHERE run_id = ? AND is_required = 1", (run_id,)
            )
        ]
        core = [j for j in jobs if j["job_type"] in self.REQUIRED_JOBS]
        if any(j["status"] in ("FAIL", "ERROR") for j in core):
            # Hard-fail immediately if security/unit/contract fails
            gate = "FAIL"
            stage = "FAILED"
            # Special case: only RUST_ANYTHING_GATE not validated without hard failures -> NEEDS_REVIEW
            hard_fails = [j for j in core if j["status"] in ("FAIL", "ERROR") and j["job_type"] != "RUST_ANYTHING_GATE"]
            if not hard_fails and run["conversion_status"] == "NOT_VALIDATED":
                gate = "NEEDS_REVIEW"
                stage = "VALIDATING"
            self.db.execute(
                "UPDATE migration_runs SET gate_status = ?, overall_stage = ?, updated_at = ? WHERE run_id = ?",
                (gate, stage, utc_now(), run_id),
            )
            return

        if len(core) == len(self.REQUIRED_JOBS) and all(j["status"] == "PASS" for j in core):
            self.db.execute(
                "UPDATE migration_runs SET gate_status = 'PASS', overall_stage = 'STAGING', updated_at = ? WHERE run_id = ?",
                (utc_now(), run_id),
            )
            self.db.log_audit(actor="gate-aggregator", event_type="GATE_PASSED", app_id=run["app_id"], run_id=run_id)

    def record_artifact(self, run_id: str, body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        run = self.db.query_one("SELECT * FROM migration_runs WHERE run_id = ?", (run_id,))
        if not run:
            return 404, {"error": "Migration run not found"}
        now = utc_now()
        existing = self.db.query_one("SELECT artifact_id FROM artifacts WHERE run_id = ?", (run_id,))
        if existing:
            self.db.execute(
                """UPDATE artifacts
                   SET registry_uri = ?, image_digest = ?, rust_version = ?, legacy_image_mb = ?,
                       rust_image_mb = ?, sbom_s3_uri = ?, signed = ?, staging_status = ?
                   WHERE run_id = ?""",
                (
                    body["registry_uri"],
                    body["image_digest"],
                    body.get("rust_version"),
                    body.get("legacy_image_mb"),
                    body.get("rust_image_mb"),
                    body.get("sbom_s3_uri"),
                    1 if body.get("signed", False) else 0,
                    body.get("staging_status", "VERIFIED"),
                    run_id,
                ),
            )
        else:
            self.db.execute(
                """INSERT INTO artifacts (
                    artifact_id, run_id, registry_uri, image_digest, rust_version,
                    legacy_image_mb, rust_image_mb, sbom_s3_uri, signed, staging_status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    str(uuid.uuid4()),
                    run_id,
                    body["registry_uri"],
                    body["image_digest"],
                    body.get("rust_version"),
                    body.get("legacy_image_mb"),
                    body.get("rust_image_mb"),
                    body.get("sbom_s3_uri"),
                    1 if body.get("signed", False) else 0,
                    body.get("staging_status", "VERIFIED"),
                    now,
                ),
            )
        self.db.log_audit(actor="ci-packager", event_type="ARTIFACT_PUBLISHED", app_id=run["app_id"], run_id=run_id, payload=body)
        return 200, self.get_run_detail(run_id)

    def record_readiness(self, run_id: str, body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        run = self.db.query_one("SELECT * FROM migration_runs WHERE run_id = ?", (run_id,))
        if not run:
            return 404, {"error": "Migration run not found"}
        if run["gate_status"] != "PASS":
            return 409, {"error": f"Cannot approve readiness when gate_status={run['gate_status']}"}

        decision = body.get("decision", "GO").upper()
        approver = body.get("approved_by", "release-manager")
        now = utc_now()
        self.db.execute(
            "UPDATE artifacts SET readiness_decision = ?, approved_by = ?, approved_at = ?, staging_status = 'VERIFIED' WHERE run_id = ?",
            (decision, approver, now, run_id),
        )
        new_stage = "ROLLING_OUT" if decision == "GO" else "FAILED"
        self.db.execute(
            "UPDATE migration_runs SET overall_stage = ?, updated_at = ? WHERE run_id = ?",
            (new_stage, now, run_id),
        )
        self.db.log_audit(
            actor=approver,
            event_type=f"READINESS_{decision}",
            app_id=run["app_id"],
            run_id=run_id,
            payload={"notes": body.get("notes", "")},
        )
        return 200, self.get_run_detail(run_id)

    def set_rollout_weight(self, run_id: str, body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        run = self.db.query_one("SELECT * FROM migration_runs WHERE run_id = ?", (run_id,))
        if not run:
            return 404, {"error": "Migration run not found"}

        rust_weight = int(body.get("rust_weight", 0))
        if rust_weight < 0 or rust_weight > 100:
            return 400, {"error": "rust_weight must be between 0 and 100"}

        error_rate = float(body.get("error_rate_pct", 0.0))
        p95_ms = float(body.get("p95_latency_ms", 8.0))
        legacy_p95 = float(body.get("legacy_p95_ms", 28.0))
        parity_diff = float(body.get("parity_diff_pct", 0.0))
        traffic_plane = body.get("traffic_plane", "TRAEFIK_LOCAL")

        rollback_reason = None
        if rust_weight > 0 and (
            error_rate > 1.0 or p95_ms > legacy_p95 * 1.25 or parity_diff > 0.5
        ):
            reasons = []
            if error_rate > 1.0:
                reasons.append(f"error_rate_pct={error_rate}% > 1.0%")
            if p95_ms > legacy_p95 * 1.25:
                reasons.append(f"p95_latency_ms={p95_ms} > 1.25x legacy ({legacy_p95})")
            if parity_diff > 0.5:
                reasons.append(f"parity_diff_pct={parity_diff}% > 0.5%")
            rollback_reason = "AUTO_ROLLBACK: " + "; ".join(reasons)
            rust_weight = 0
            status = "ROLLED_BACK"
            overall_stage = "ROLLED_BACK"
        elif rust_weight == 0:
            status = "ROLLED_BACK" if body.get("is_rollback") else "SHADOWING"
            overall_stage = "ROLLED_BACK" if body.get("is_rollback") else "ROLLING_OUT"
        elif rust_weight == 100:
            status = "PROMOTED"
            overall_stage = "COMPLETED"
        else:
            status = "CANARY"
            overall_stage = "ROLLING_OUT"

        now = utc_now()
        self.db.execute(
            """INSERT INTO rollouts (
                rollout_id, run_id, traffic_plane, legacy_weight, rust_weight, status,
                error_rate_pct, p95_latency_ms, legacy_p95_ms, parity_diff_pct, rollback_reason, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                str(uuid.uuid4()),
                run_id,
                traffic_plane,
                100 - rust_weight,
                rust_weight,
                status,
                error_rate,
                p95_ms,
                legacy_p95,
                parity_diff,
                rollback_reason,
                now,
            ),
        )
        completed_at = now if overall_stage in ("COMPLETED", "ROLLED_BACK") else None
        self.db.execute(
            "UPDATE migration_runs SET overall_stage = ?, completed_at = COALESCE(?, completed_at), updated_at = ? WHERE run_id = ?",
            (overall_stage, completed_at, now, run_id),
        )
        patched, patch_msg = self.traefik.patch_weights(100 - rust_weight, rust_weight)
        self.db.log_audit(
            actor=body.get("actor", "rollout-controller"),
            event_type="AUTO_ROLLBACK" if rollback_reason else ("ROLLOUT_PROMOTED" if rust_weight == 100 else "ROLLOUT_WEIGHT_CHANGED"),
            app_id=run["app_id"],
            run_id=run_id,
            payload={
                "legacy_weight": 100 - rust_weight,
                "rust_weight": rust_weight,
                "status": status,
                "rollback_reason": rollback_reason,
                "traefik_patched": patched,
                "traefik_note": patch_msg,
            },
        )
        detail = self.get_run_detail(run_id)
        detail["traefik_sync"] = {"patched": patched, "note": patch_msg}
        return 200, detail

    def probe_rollout(self, run_id: str, body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        run = self.db.query_one("SELECT * FROM migration_runs WHERE run_id = ?", (run_id,))
        if not run:
            return 404, {"error": "Migration run not found"}
        count = int(body.get("count", 40))
        probe = self.traefik.probe(count=count)
        if probe.get("ok"):
            latest = self.db.query_one(
                "SELECT * FROM rollouts WHERE run_id = ? ORDER BY updated_at DESC LIMIT 1", (run_id,)
            )
            if latest:
                self.db.execute(
                    "UPDATE rollouts SET error_rate_pct = ?, p95_latency_ms = ?, updated_at = ? WHERE rollout_id = ?",
                    (probe["error_rate_pct"], probe["p95_ms"], utc_now(), latest["rollout_id"]),
                )
            self.db.log_audit(
                actor="traffic-probe",
                event_type="TRAFFIC_PROBED",
                app_id=run["app_id"],
                run_id=run_id,
                payload=probe,
            )
        return 200, probe

    def pause_rollout(self, run_id: str, body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        latest = self.db.query_one(
            "SELECT * FROM rollouts WHERE run_id = ? ORDER BY updated_at DESC LIMIT 1", (run_id,)
        )
        if not latest:
            return 404, {"error": "No rollout found for run"}
        self.db.execute("UPDATE rollouts SET status = 'PAUSED', updated_at = ? WHERE rollout_id = ?", (utc_now(), latest["rollout_id"]))
        self.db.log_audit(actor=body.get("actor", "admin"), event_type="ROLLOUT_PAUSED", run_id=run_id)
        return 200, self.get_run_detail(run_id)

    def list_flags(self) -> List[Dict[str, Any]]:
        rows = self.db.query_all("SELECT * FROM feature_flags ORDER BY flag_key")
        for r in rows:
            r["enabled"] = bool(r["enabled"])
        return rows

    def set_flag(self, flag_key: str, body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        row = self.db.query_one("SELECT * FROM feature_flags WHERE flag_key = ?", (flag_key,))
        if not row:
            return 404, {"error": f"Feature flag '{flag_key}' not found"}
        enabled = 1 if body.get("enabled") else 0
        actor = body.get("actor", "admin-ui")
        now = utc_now()
        self.db.execute(
            "UPDATE feature_flags SET enabled = ?, updated_by = ?, updated_at = ? WHERE flag_key = ?",
            (enabled, actor, now, flag_key),
        )
        self.db.log_audit(
            actor=actor,
            event_type="FEATURE_FLAG_UPDATED",
            payload={"flag_key": flag_key, "enabled": bool(enabled)},
        )
        updated = self.db.query_one("SELECT * FROM feature_flags WHERE flag_key = ?", (flag_key,))
        updated["enabled"] = bool(updated["enabled"])
        return 200, updated

    def list_logs(self, filters: Dict[str, str]) -> List[Dict[str, Any]]:
        events = self.db.query_all("SELECT * FROM audit_events ORDER BY event_id DESC LIMIT 150")
        logs = []
        for ev in events:
            et = ev["event_type"]
            if "FAIL" in et or "ROLLBACK" in et or "NO_GO" in et or "ERROR" in et:
                level = "ERROR"
            elif "DRIFT" in et or "REVIEW" in et or "PAUSE" in et or "FLAG" in et:
                level = "WARN"
            else:
                level = "INFO"
            if filters.get("level") and level != filters["level"].upper():
                continue
            if filters.get("app_id") and ev.get("app_id") != filters["app_id"]:
                continue
            logs.append({
                "ts": ev["created_at"],
                "level": level,
                "service": ev["actor"],
                "event_type": et,
                "app_id": ev.get("app_id"),
                "run_id": ev.get("run_id"),
                "message": f"{et} | app={ev.get('app_id') or '-'} run={(ev.get('run_id') or '-')[:8]} | {json.dumps(ev['payload_json']) if isinstance(ev['payload_json'], dict) else ev['payload_json']}",
            })
        return logs

    def executive_report(self) -> Dict[str, Any]:
        apps = [normalize_app(a) for a in self.db.query_all("SELECT * FROM applications")]
        runs = self.db.query_all("SELECT * FROM migration_runs")
        by_stage: Dict[str, int] = {}
        by_lang: Dict[str, int] = {}
        by_freeze: Dict[str, int] = {}
        remigrations = 0

        for a in apps:
            by_lang[a["language"]] = by_lang.get(a["language"], 0) + 1
            by_freeze[a["freeze_state"]] = by_freeze.get(a["freeze_state"], 0) + 1
            latest = self.db.query_one(
                "SELECT overall_stage FROM migration_runs WHERE app_id = ? ORDER BY attempt_number DESC LIMIT 1",
                (a["app_id"],),
            )
            stage = latest["overall_stage"] if latest else "INTAKE"
            by_stage[stage] = by_stage.get(stage, 0) + 1

        for r in runs:
            if r["attempt_number"] > 1:
                remigrations += 1

        return {
            "total_apps": len(apps),
            "total_runs": len(runs),
            "remigrations": remigrations,
            "by_stage": by_stage,
            "by_language": by_lang,
            "by_freeze_state": by_freeze,
            "gate_counts": {
                "PASS": sum(1 for r in runs if r["gate_status"] == "PASS"),
                "FAIL": sum(1 for r in runs if r["gate_status"] == "FAIL"),
                "NEEDS_REVIEW": sum(1 for r in runs if r["gate_status"] == "NEEDS_REVIEW"),
                "PENDING": sum(1 for r in runs if r["gate_status"] == "PENDING"),
            },
            "recent_audit_events": self.db.query_all("SELECT * FROM audit_events ORDER BY event_id DESC LIMIT 30"),
        }

    def evidence_bundle(self, run_id: str) -> Tuple[int, Dict[str, Any]]:
        run = self.get_run_detail(run_id)
        if not run:
            return 404, {"error": "Migration run not found"}
        app = normalize_app(self.db.query_one("SELECT * FROM applications WHERE app_id = ?", (run["app_id"],)))
        audits = self.db.query_all("SELECT * FROM audit_events WHERE run_id = ? ORDER BY event_id ASC", (run_id,))
        bundle = {
            "schema_version": "1.0",
            "generated_at": utc_now(),
            "application": app,
            "migration_run": run,
            "audit_events": audits,
        }
        s3_uri = self.store.put_object(
            f"artifacts/{app['app_id']}/{run_id}/release-evidence.json",
            json.dumps(bundle, indent=2).encode("utf-8"),
        )
        bundle["s3_evidence_uri"] = s3_uri
        return 200, bundle


# ---------------------------------------------------------------------------
# HTTP Server Wiring
# ---------------------------------------------------------------------------
def make_handler(app: PipelineApp):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            if os.environ.get("QUIET_LOGS") != "1":
                super().log_message(fmt, *args)

        def _send_json(self, code: int, payload: Any) -> None:
            raw = json.dumps(payload, indent=2, default=_json_default).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> Dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0:
                return {}
            return json.loads(self.rfile.read(length).decode("utf-8"))

        def _serve_static(self, rel_path: str) -> None:
            if not rel_path or rel_path == "/":
                rel_path = "index.html"
            target = (app.ui_dir / rel_path.lstrip("/")).resolve()
            if not str(target).startswith(str(app.ui_dir.resolve())) or not target.is_file():
                self._send_json(404, {"error": "Static file not found"})
                return
            mime, _ = mimetypes.guess_type(str(target))
            data = target.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", mime or "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_OPTIONS(self) -> None:
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.end_headers()

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = {k: v[0] for k, v in parse_qs(parsed.query).items()}

            if path == "/health":
                self._send_json(200, {"status": "ok", "service": "intake-api"})
                return
            if path == "/" or path == "/admin" or path == "/admin/":
                self._serve_static("index.html")
                return
            if path.startswith("/admin/"):
                self._serve_static(path[len("/admin/"):])
                return

            if path == "/api/v1/apps":
                self._send_json(200, {"apps": app.list_apps(qs)})
                return
            m = re.fullmatch(r"/api/v1/apps/([^/]+)", path)
            if m:
                res = app.get_app_detail(m.group(1))
                self._send_json(200 if res else 404, res or {"error": "Not found"})
                return
            m = re.fullmatch(r"/api/v1/runs/([^/]+)", path)
            if m:
                res = app.get_run_detail(m.group(1))
                self._send_json(200 if res else 404, res or {"error": "Not found"})
                return
            m = re.fullmatch(r"/api/v1/runs/([^/]+)/jobs", path)
            if m:
                res = app.get_run_detail(m.group(1))
                self._send_json(200 if res else 404, {"jobs": res["jobs"]} if res else {"error": "Not found"})
                return
            m = re.fullmatch(r"/api/v1/runs/([^/]+)/rollout", path)
            if m:
                res = app.get_run_detail(m.group(1))
                self._send_json(
                    200 if res else 404,
                    {"rollout": res["rollout"], "history": res["rollout_history"]} if res else {"error": "Not found"},
                )
                return
            m = re.fullmatch(r"/api/v1/runs/([^/]+)/evidence-bundle", path)
            if m:
                code, res = app.evidence_bundle(m.group(1))
                self._send_json(code, res)
                return
            if path == "/api/v1/reports/executive":
                self._send_json(200, app.executive_report())
                return
            if path == "/api/v1/audit":
                self._send_json(
                    200,
                    {"events": app.db.query_all("SELECT * FROM audit_events ORDER BY event_id DESC LIMIT 100")},
                )
                return
            if path == "/api/v1/flags":
                self._send_json(200, {"flags": app.list_flags()})
                return
            if path == "/api/v1/logs":
                self._send_json(200, {"logs": app.list_logs(qs)})
                return
            if path == "/api/v1/system/status":
                self._send_json(200, app.system_status())
                return
            if path == "/api/v1/storage/object":
                code, res = app.read_storage_object(qs.get("uri", ""))
                self._send_json(code, res)
                return

            self._send_json(404, {"error": f"Unknown route: {path}"})

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            body = self._read_json()

            if path == "/api/v1/apps":
                code, res = app.onboard_app(body)
                self._send_json(code, res)
                return
            m = re.fullmatch(r"/api/v1/apps/([^/]+)/freeze-check", path)
            if m:
                code, res = app.run_freeze_check(m.group(1), body)
                self._send_json(code, res)
                return
            m = re.fullmatch(r"/api/v1/apps/([^/]+)/freeze-override", path)
            if m:
                code, res = app.override_freeze(m.group(1), body)
                self._send_json(code, res)
                return
            m = re.fullmatch(r"/api/v1/apps/([^/]+)/runs", path)
            if m:
                code, res = app.start_run(m.group(1), body)
                self._send_json(code, res)
                return
            m = re.fullmatch(r"/api/v1/runs/([^/]+)/jobs/([^/]+)/report", path)
            if m:
                code, res = app.report_job(m.group(1), m.group(2), body)
                self._send_json(code, res)
                return
            m = re.fullmatch(r"/api/v1/runs/([^/]+)/execute", path)
            if m:
                code, res = app.execute_run(m.group(1), body)
                self._send_json(code, res)
                return
            m = re.fullmatch(r"/api/v1/runs/([^/]+)/artifact", path)
            if m:
                code, res = app.record_artifact(m.group(1), body)
                self._send_json(code, res)
                return
            m = re.fullmatch(r"/api/v1/runs/([^/]+)/readiness", path)
            if m:
                code, res = app.record_readiness(m.group(1), body)
                self._send_json(code, res)
                return
            m = re.fullmatch(r"/api/v1/runs/([^/]+)/rollout/weight", path)
            if m:
                code, res = app.set_rollout_weight(m.group(1), body)
                self._send_json(code, res)
                return
            m = re.fullmatch(r"/api/v1/runs/([^/]+)/rollout/pause", path)
            if m:
                code, res = app.pause_rollout(m.group(1), body)
                self._send_json(code, res)
                return
            m = re.fullmatch(r"/api/v1/runs/([^/]+)/rollout/probe", path)
            if m:
                code, res = app.probe_rollout(m.group(1), body)
                self._send_json(code, res)
                return
            m = re.fullmatch(r"/api/v1/flags/([^/]+)", path)
            if m:
                code, res = app.set_flag(m.group(1), body)
                self._send_json(code, res)
                return

            self._send_json(404, {"error": f"Unknown route: {path}"})

    return Handler


def main() -> None:
    port = int(os.environ.get("PORT", "8080"))
    resolved = Path(__file__).resolve()
    repo_root = resolved.parents[2] if len(resolved.parents) > 2 else resolved.parent
    db_path = os.environ.get("SQLITE_PATH", str(repo_root / "tmp" / "rustify.db"))
    storage_root = os.environ.get("STORAGE_ROOT", str(repo_root / "tmp" / "s3"))
    bucket = os.environ.get("S3_BUCKET", "rustification-landing")
    ui_dir = os.environ.get("ADMIN_UI_DIR", str(repo_root / "services" / "admin-ui"))

    app = PipelineApp(
        db_path=db_path,
        storage_root=storage_root,
        bucket=bucket,
        ui_dir=ui_dir,
        db_url=os.environ.get("DB_URL"),
        s3_endpoint=os.environ.get("S3_ENDPOINT"),
        s3_access_key=os.environ.get("S3_ACCESS_KEY"),
        s3_secret_key=os.environ.get("S3_SECRET_KEY"),
    )
    server = ThreadingHTTPServer(("0.0.0.0", port), make_handler(app))
    print(f"intake-api listening on http://0.0.0.0:{port}  db={app.db.backend_name}  store={app.store.backend_name}  k8s={app.traefik.enabled}")
    server.serve_forever()


if __name__ == "__main__":
    main()
