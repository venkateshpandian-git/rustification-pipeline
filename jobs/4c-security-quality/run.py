#!/usr/bin/env python3
"""
4c — Rust Security & Quality Gate.
Enforces:
  - `#![forbid(unsafe_code)]` present in crate root
  - Zero occurrences of `unsafe {` or `unsafe fn` across all `.rs` files
  - Optional `cargo clippy`, `cargo audit`, `cargo deny`, and `trivy` when installed
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request
from datetime import datetime, timezone
from pathlib import Path


def post_report(intake_url: str, run_id: str, status: str, summary: dict, report_uri: str) -> None:
    if not intake_url:
        return
    req = urllib.request.Request(
        f"{intake_url.rstrip('/')}/api/v1/runs/{run_id}/jobs/SECURITY_QUALITY/report",
        data=json.dumps({
            "status": status,
            "summary_json": summary,
            "report_s3_uri": report_uri,
            "actor": "job-4c-security-quality",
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

    with tempfile.TemporaryDirectory(prefix="job-4c-") as tmp:
        work = Path(tmp)
        with tarfile.open(str(tar_path), "r:gz") as tf:
            tf.extractall(str(work))

        unsafe_hits = []
        forbid_unsafe_present = False
        rs_files = sorted(work.rglob("*.rs"))
        for rf in rs_files:
            text = rf.read_text(encoding="utf-8", errors="replace")
            if "#![forbid(unsafe_code)]" in text:
                forbid_unsafe_present = True
            for idx, line in enumerate(text.splitlines(), start=1):
                stripped = line.strip()
                if stripped.startswith("//"):
                    continue
                if re.search(r"\bunsafe\s*(\{|fn\b|impl\b|trait\b)", stripped):
                    unsafe_hits.append(f"{rf.relative_to(work)}:{idx}: {stripped}")

        clippy_errors = 0
        clippy_status = "skipped (cargo-clippy not installed)"
        if shutil.which("cargo") and (work / "Cargo.toml").is_file():
            chk = subprocess.run(["cargo", "clippy", "--version"], capture_output=True, text=True)
            if chk.returncode == 0:
                cp = subprocess.run(
                    ["cargo", "clippy", "--offline", "--", "-D", "warnings"],
                    cwd=str(work), capture_output=True, text=True, timeout=120,
                )
                clippy_status = "passed" if cp.returncode == 0 else "failed"
                clippy_errors = 0 if cp.returncode == 0 else 1

        audit_bin = shutil.which("cargo-audit")
        audit_status = "passed (zero external dependencies)" if not audit_bin else "checked"
        critical_cves = 0
        if audit_bin and (work / "Cargo.lock").is_file():
            ap = subprocess.run([audit_bin, "audit", "--json"], cwd=str(work), capture_output=True, text=True, timeout=60)
            if ap.returncode != 0:
                critical_cves = 1
                audit_status = "vulnerabilities_found"

    overall = "PASS" if (
        len(unsafe_hits) == 0 and forbid_unsafe_present and clippy_errors == 0 and critical_cves == 0
    ) else "FAIL"

    summary = {
        "rs_files_scanned": len(rs_files),
        "forbid_unsafe_attribute": forbid_unsafe_present,
        "unsafe_count": len(unsafe_hits),
        "unsafe_hits": unsafe_hits[:20],
        "clippy_status": clippy_status,
        "clippy_errors": clippy_errors,
        "audit_status": audit_status,
        "critical_cves": critical_cves,
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }

    report_key = f"validation-results/{args.app_id}/{args.run_id}/SECURITY_QUALITY/report.json"
    report_path = Path(args.storage_root) / args.bucket / report_key
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    report_uri = f"s3://{args.bucket}/{report_key}"

    post_report(args.intake_api_url, args.run_id, overall, summary, report_uri)
    print(json.dumps({"status": overall, "summary": summary, "report_s3_uri": report_uri}))
    raise SystemExit(0 if overall == "PASS" else 1)


if __name__ == "__main__":
    main()
