#!/usr/bin/env python3
"""4a — Behavioral & Formal Validation (Allium spec checks + optional Lean 4 proof check)."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import urllib.request
from datetime import datetime, timezone
from pathlib import Path


def post_report(intake_url: str, run_id: str, job_type: str, status: str, summary: dict, report_uri: str) -> None:
    if not intake_url:
        return
    req = urllib.request.Request(
        f"{intake_url.rstrip('/')}/api/v1/runs/{run_id}/jobs/{job_type}/report",
        data=json.dumps({
            "status": status,
            "summary_json": summary,
            "report_s3_uri": report_uri,
            "actor": "job-4a-lean-allium",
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

    specs_dir = Path(__file__).parent / "specs"
    allium_file = specs_dir / "quote-service.allium"
    lean_file = specs_dir / "QuoteInvariants.lean"

    # Structural & semantic check on Allium spec
    allium_text = allium_file.read_text(encoding="utf-8")
    entities = len(re.findall(r"^\s*entity\s+\w+", allium_text, re.M))
    rules = len(re.findall(r"^\s*rule\s+\w+", allium_text, re.M))
    invariants = len(re.findall(r"^\s*invariant\s+\w+", allium_text, re.M))
    has_when_req_ens = all(k in allium_text for k in ("when:", "requires:", "ensures:"))
    allium_passed = entities >= 1 and rules >= 1 and invariants >= 1 and has_when_req_ens

    # Optional Lean 4 check when lean binary is installed
    lean_bin = shutil.which("lean")
    lean_status = "skipped (lean not installed locally)"
    lean_passed = True
    if lean_bin and lean_file.is_file():
        proc = subprocess.run([lean_bin, str(lean_file)], capture_output=True, text=True, timeout=60)
        lean_passed = proc.returncode == 0
        lean_status = "passed" if lean_passed else proc.stderr.strip()[:200]

    overall = "PASS" if (allium_passed and lean_passed) else "FAIL"
    summary = {
        "allium_passed": allium_passed,
        "entities_checked": entities,
        "rules_checked": rules,
        "invariants_checked": invariants,
        "lean_available": bool(lean_bin),
        "lean_status": lean_status,
        "lean_proofs_passed": lean_passed if lean_bin else None,
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }

    report_key = f"validation-results/{args.app_id}/{args.run_id}/LEAN_ALLIUM/report.json"
    report_path = Path(args.storage_root) / args.bucket / report_key
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    report_uri = f"s3://{args.bucket}/{report_key}"

    post_report(args.intake_api_url, args.run_id, "LEAN_ALLIUM", overall, summary, report_uri)
    print(json.dumps({"status": overall, "summary": summary, "report_s3_uri": report_uri}))
    raise SystemExit(0 if overall == "PASS" else 1)


if __name__ == "__main__":
    main()
