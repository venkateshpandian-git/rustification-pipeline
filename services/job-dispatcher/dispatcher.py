#!/usr/bin/env python3
"""
K8s Job Dispatcher — bridges Step Functions .waitForTaskToken callbacks to
ephemeral Kubernetes Job pods in the `validation` namespace (or runs local
subprocesses when EXECUTION_MODE=LOCAL for sandbox/CI testing).

Honors MAX_CONCURRENT_JOBS so parallel ASL branches never spike local RAM.
"""

from __future__ import annotations

import concurrent.futures
import json
import os
import subprocess
import sys
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List

JOB_SCRIPTS = {
    "LEAN_ALLIUM": "jobs/4a-lean-allium/run.py",
    "UNIT_BDD": "jobs/4b-unit-bdd/run.py",
    "SECURITY_QUALITY": "jobs/4c-security-quality/run.py",
    "PERF_CONTRACT_DAST": "jobs/4d-perf-contract-dast/run.py",
}


def build_k8s_job_manifest(run_id: str, job_type: str, registry: str, namespace: str, s3_dest_uri: str) -> Dict[str, Any]:
    short = run_id[:8]
    slug = job_type.lower().replace("_", "-")
    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {
            "name": f"val-{slug}-{short}",
            "namespace": namespace,
            "labels": {"run-id": run_id, "job-type": job_type},
        },
        "spec": {
            "ttlSecondsAfterFinished": 60,
            "backoffLimit": 0,
            "template": {
                "spec": {
                    "restartPolicy": "Never",
                    "containers": [
                        {
                            "name": slug,
                            "image": f"{registry}/job-{slug}:local",
                            "imagePullPolicy": "IfNotPresent",
                            "env": [
                                {"name": "RUN_ID", "value": run_id},
                                {"name": "JOB_TYPE", "value": job_type},
                                {"name": "S3_DEST_URI", "value": s3_dest_uri},
                            ],
                            "resources": {
                                "requests": {"cpu": "100m", "memory": "128Mi"},
                                "limits": {"memory": "768Mi"},
                            },
                            "volumeMounts": [
                                {"name": "cargo-cache", "mountPath": "/cargo-cache"}
                            ],
                        }
                    ],
                    "volumes": [
                        {"name": "cargo-cache", "persistentVolumeClaim": {"claimName": "cargo-cache-pvc"}}
                    ],
                }
            },
        },
    }


def dispatch_local_parallel(
    repo_root: Path,
    run_id: str,
    app_id: str,
    s3_dest_uri: str,
    storage_root: str,
    bucket: str,
    intake_api_url: str,
    max_concurrent: int = 2,
    job_types: List[str] = None,
) -> Dict[str, Dict[str, Any]]:
    selected = job_types or list(JOB_SCRIPTS.keys())
    sem = threading.Semaphore(max_concurrent)
    results: Dict[str, Dict[str, Any]] = {}

    def run_one(jt: str) -> tuple[str, Dict[str, Any]]:
        with sem:
            script = repo_root / JOB_SCRIPTS[jt]
            cmd = [
                sys.executable,
                str(script),
                "--run-id", run_id,
                "--app-id", app_id,
                "--s3-dest-uri", s3_dest_uri,
                "--storage-root", storage_root,
                "--bucket", bucket,
                "--intake-api-url", intake_api_url,
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True)
            try:
                payload = json.loads(proc.stdout.strip().splitlines()[-1]) if proc.stdout.strip() else {}
            except Exception:
                payload = {"status": "ERROR", "raw_stdout": proc.stdout, "raw_stderr": proc.stderr}
            if proc.returncode != 0 and payload.get("status") not in ("FAIL", "ERROR"):
                payload["status"] = "FAIL"
                payload["stderr"] = proc.stderr
            return jt, payload

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_concurrent) as pool:
        futures = [pool.submit(run_one, jt) for jt in selected]
        for fut in concurrent.futures.as_completed(futures):
            jt, res = fut.result()
            results[jt] = res
    return results


class DispatcherHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/health":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"status":"ok","service":"job-dispatcher"}')
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self) -> None:
        if self.path == "/dispatch":
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            mode = os.environ.get("EXECUTION_MODE", "K8S")
            if mode == "K8S":
                manifest = build_k8s_job_manifest(
                    run_id=body["run_id"],
                    job_type=body["job_type"],
                    registry=os.environ.get("REGISTRY", "rustify-registry.localhost:5111"),
                    namespace=os.environ.get("VALIDATION_NAMESPACE", "validation"),
                    s3_dest_uri=body.get("s3_dest_uri", ""),
                )
                resp = {"mode": "K8S", "manifest": manifest}
            else:
                repo_root = Path(__file__).resolve().parents[2]
                resp = {
                    "mode": "LOCAL",
                    "results": dispatch_local_parallel(
                        repo_root=repo_root,
                        run_id=body["run_id"],
                        app_id=body["app_id"],
                        s3_dest_uri=body["s3_dest_uri"],
                        storage_root=body.get("storage_root", "tmp/s3"),
                        bucket=body.get("bucket", "rustification-landing"),
                        intake_api_url=os.environ.get("INTAKE_API_URL", "http://localhost:8080"),
                        max_concurrent=int(os.environ.get("MAX_CONCURRENT_JOBS", "2")),
                    ),
                }
            raw = json.dumps(resp).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        self.send_response(404)
        self.end_headers()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8084"))
    print(f"job-dispatcher listening on http://0.0.0.0:{port}")
    ThreadingHTTPServer(("0.0.0.0", port), DispatcherHandler).serve_forever()
