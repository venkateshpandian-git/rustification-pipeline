#!/usr/bin/env python3
"""4b — Unit Tests (`cargo test`) & Cucumber-style BDD Scenarios."""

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
        f"{intake_url.rstrip('/')}/api/v1/runs/{run_id}/jobs/UNIT_BDD/report",
        data=json.dumps({
            "status": status,
            "summary_json": summary,
            "report_s3_uri": report_uri,
            "actor": "job-4b-unit-bdd",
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

    feature_path = Path(__file__).parent / "features" / "quote.feature"
    scenarios = re.findall(r"^\s*Scenario:\s*(.+)$", feature_path.read_text(encoding="utf-8"), re.M)

    with tempfile.TemporaryDirectory(prefix="job-4b-") as tmp:
        work = Path(tmp)
        with tarfile.open(str(tar_path), "r:gz") as tf:
            tf.extractall(str(work))

        unit_passed = 0
        unit_failed = 0
        cargo_bin = shutil.which("cargo")
        cargo_output = ""
        if cargo_bin and (work / "Cargo.toml").is_file():
            proc = subprocess.run([cargo_bin, "test", "--offline"], cwd=str(work), capture_output=True, text=True, timeout=120)
            cargo_output = proc.stdout + "\n" + proc.stderr
            m = re.search(r"test result:\s+\w+\.\s+(\d+)\s+passed;\s+(\d+)\s+failed", cargo_output)
            if m:
                unit_passed = int(m.group(1))
                unit_failed = int(m.group(2))
            elif proc.returncode != 0:
                unit_failed = 1
        else:
            unit_failed = 1
            cargo_output = "cargo or Cargo.toml missing"

        # Execute BDD feature checks directly against the compiled Rust binary when available
        bdd_passed = 0
        bdd_failed = 0
        rustc_bin = shutil.which("rustc")
        main_rs = work / "src" / "main.rs"
        if rustc_bin and main_rs.is_file() and unit_failed == 0:
            test_bin = work / "rust_quote_bdd"
            comp = subprocess.run([rustc_bin, "--edition", "2021", str(main_rs), "-o", str(test_bin)], capture_output=True, text=True)
            if comp.returncode == 0:
                cases = [
                    ("100.00", "gold", 15.0, 85.0),
                    ("200.00", "silver", 20.0, 180.0),
                    ("50.00", "standard", 0.0, 50.0),
                ]
                for amt, tier, exp_disc, exp_tot in cases:
                    out = subprocess.run([str(test_bin), "--quote", amt, tier], capture_output=True, text=True, timeout=10)
                    if out.returncode == 0:
                        data = json.loads(out.stdout.strip())
                        if abs(data["discount"] - exp_disc) < 1e-6 and abs(data["total"] - exp_tot) < 1e-6:
                            bdd_passed += 1
                        else:
                            bdd_failed += 1
                    else:
                        bdd_failed += 1
            else:
                bdd_failed = len(scenarios)

    overall = "PASS" if (unit_passed > 0 and unit_failed == 0 and bdd_passed == len(scenarios) and bdd_failed == 0) else "FAIL"
    summary = {
        "unit_passed": unit_passed,
        "unit_failed": unit_failed,
        "bdd_scenarios_total": len(scenarios),
        "bdd_scenarios_passed": bdd_passed,
        "bdd_scenarios_failed": bdd_failed,
        "feature_file": "features/quote.feature",
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }

    report_key = f"validation-results/{args.app_id}/{args.run_id}/UNIT_BDD/report.json"
    report_path = Path(args.storage_root) / args.bucket / report_key
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    report_uri = f"s3://{args.bucket}/{report_key}"

    post_report(args.intake_api_url, args.run_id, overall, summary, report_uri)
    print(json.dumps({"status": overall, "summary": summary, "report_s3_uri": report_uri}))
    raise SystemExit(0 if overall == "PASS" else 1)


if __name__ == "__main__":
    main()
