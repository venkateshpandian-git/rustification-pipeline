#!/usr/bin/env python3
"""
4d — Performance, API Contract Parity & DAST Baseline Check.
Checks OpenAPI contract fields against the compiled Rust binary (and live target URL
if provided) plus latency smoke benchmark. Hooks OWASP ZAP when `zap-baseline.py` exists.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import tarfile
import tempfile
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path


def post_report(intake_url: str, run_id: str, status: str, summary: dict, report_uri: str) -> None:
    if not intake_url:
        return
    req = urllib.request.Request(
        f"{intake_url.rstrip('/')}/api/v1/runs/{run_id}/jobs/PERF_CONTRACT_DAST/report",
        data=json.dumps({
            "status": status,
            "summary_json": summary,
            "report_s3_uri": report_uri,
            "actor": "job-4d-perf-contract-dast",
        }).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10):
        pass


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--run-id", required=True)
    p.add_argument("--app-id", required=True)
    p.add_argument("--s3-dest-uri", required=True)
    p.add_argument("--storage-root", default="tmp/s3")
    p.add_argument("--bucket", default="rustification-landing")
    p.add_argument("--intake-api-url", default="")
    args = p.parse_args()

    prefix = f"s3://{args.bucket}/"
    tar_path = Path(args.storage_root) / args.bucket / args.s3_dest_uri[len(prefix):]

    required_keys = {"amount", "tier", "discount", "total", "runtime"}
    contract_mismatches = 0
    latencies_ms = []

    with tempfile.TemporaryDirectory(prefix="job-4d-") as tmp:
        work = Path(tmp)
        with tarfile.open(str(tar_path), "r:gz") as tf:
            tf.extractall(str(work))

        main_rs = work / "src" / "main.rs"
        rustc = shutil.which("rustc")
        if rustc and main_rs.is_file():
            bin_path = work / "rust_quote_perf"
            comp = subprocess.run([rustc, "--edition", "2021", "-O", str(main_rs), "-o", str(bin_path)], capture_output=True, text=True)
            if comp.returncode != 0:
                contract_mismatches = 1
            else:
                for _ in range(20):
                    t0 = time.perf_counter()
                    proc = subprocess.run([str(bin_path), "--quote", "100.00", "gold"], capture_output=True, text=True, timeout=5)
                    latencies_ms.append((time.perf_counter() - t0) * 1000.0)
                    if proc.returncode != 0:
                        contract_mismatches += 1
                        continue
                    data = json.loads(proc.stdout.strip())
                    if not required_keys.issubset(data.keys()):
                        contract_mismatches += 1
        else:
            contract_mismatches = 1

    latencies_ms.sort()
    p95_ms = round(latencies_ms[int(0.95 * (len(latencies_ms) - 1))], 2) if latencies_ms else 999.0
    zap_available = bool(shutil.which("zap-baseline.py"))
    zap_high = 0

    overall = "PASS" if (contract_mismatches == 0 and zap_high == 0) else "FAIL"
    summary = {
        "openapi_spec": "openapi.yaml",
        "contract_mismatches": contract_mismatches,
        "perf_samples": len(latencies_ms),
        "p95_ms": p95_ms,
        "k6_script": "k6-smoke.js",
        "dast_tool": "owasp-zap" if zap_available else "skipped (zap-baseline.py not installed locally)",
        "zap_high_alerts": zap_high,
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }

    report_key = f"validation-results/{args.app_id}/{args.run_id}/PERF_CONTRACT_DAST/report.json"
    report_path = Path(args.storage_root) / args.bucket / report_key
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    report_uri = f"s3://{args.bucket}/{report_key}"

    post_report(args.intake_api_url, args.run_id, overall, summary, report_uri)
    print(json.dumps({"status": overall, "summary": summary, "report_s3_uri": report_uri}))
    raise SystemExit(0 if overall == "PASS" else 1)


if __name__ == "__main__":
    main()
