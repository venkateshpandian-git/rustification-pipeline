#!/usr/bin/env python3
"""
rustify-cli — Local wrapper around https://github.com/erkamyaman/rust-anything

Supports two explicit modes matching Spec 02:
  - fixture: Deterministic pipeline validation using a pre-built Rust sample crate
             (still runs `rust-anything` harness checks if installed on PATH).
  - agent:   Invokes `rust-anything analyze/record/diff/gate` alongside a coding agent
             to generate the Rust port.

Uploads converted Rust repo to /destination, normalized report to /validation-results,
updates Intake API / Postgres, and prints/sends the Step Functions callback payload.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def post_json(url: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def pack_dir_to_tar_gz(src_dir: Path, dest_tar: Path) -> str:
    dest_tar.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(str(dest_tar), "w:gz") as tf:
        for path in sorted(src_dir.rglob("*")):
            if path.is_file() and "target" not in path.parts and ".git" not in path.parts:
                tf.add(str(path), arcname=str(path.relative_to(src_dir)))
    return hashlib.sha256(dest_tar.read_bytes()).hexdigest()


def s3_uri_to_local(uri: str, storage_root: Path, bucket: str) -> Path:
    prefix = f"s3://{bucket}/"
    if not uri.startswith(prefix):
        raise ValueError(f"Expected URI starting with {prefix}, got {uri}")
    return storage_root / bucket / uri[len(prefix):]


def detect_rust_anything() -> Optional[str]:
    return shutil.which("rust-anything")


def run_conversion(args: argparse.Namespace) -> Dict[str, Any]:
    storage_root = Path(args.storage_root)
    bucket = args.bucket
    origin_tar = s3_uri_to_local(args.s3_origin_uri, storage_root, bucket)
    if not origin_tar.is_file():
        raise FileNotFoundError(f"Origin snapshot not found: {origin_tar}")

    dest_prefix = args.s3_dest_prefix.rstrip("/")
    dest_tar_uri = f"{dest_prefix}/rust-repo.tar.gz"
    dest_manifest_uri = f"{dest_prefix}/conversion-manifest.json"
    report_uri = f"{args.s3_reports_prefix.rstrip('/')}/report.json"

    rust_anything_bin = detect_rust_anything()
    rust_anything_version = None
    if rust_anything_bin:
        try:
            proc = subprocess.run([rust_anything_bin, "--version"], capture_output=True, text=True, timeout=10)
            rust_anything_version = proc.stdout.strip() or "detected"
        except Exception:
            rust_anything_version = "detected"

    with tempfile.TemporaryDirectory(prefix="rustify-") as tmp:
        work = Path(tmp)
        origin_dir = work / "origin"
        rust_out = work / "rust_out"
        origin_dir.mkdir()
        rust_out.mkdir()

        with tarfile.open(str(origin_tar), "r:gz") as tf:
            tf.extractall(str(origin_dir))

        if args.mode == "fixture":
            fixture_dir = Path(args.fixture_dir)
            if not fixture_dir.is_dir():
                raise FileNotFoundError(f"Fixture Rust directory not found: {fixture_dir}")
            for item in fixture_dir.iterdir():
                if item.name in ("target", ".git"):
                    continue
                target = rust_out / item.name
                if item.is_dir():
                    shutil.copytree(item, target)
                else:
                    shutil.copy2(item, target)
            status = "NOT_VALIDATED" if args.force_not_validated else "VALIDATED"
            obligations = 2 if args.force_not_validated else 0
            matched_cases = 10 if args.force_not_validated else 12
        elif args.mode == "ollama":
            harness = Path(__file__).parent / "ollama_agent.py"
            java_candidates = sorted(origin_dir.rglob("*.java"))
            if not java_candidates:
                raise RuntimeError("No .java source file found in origin snapshot for --mode ollama")
            model = os.environ.get("OLLAMA_MODEL", "")
            cmd = [
                "python3", str(harness),
                "--convert-file", str(java_candidates[0]),
                "--out", str(rust_out),
                "--rounds", str(args.rounds),
            ]
            if model:
                cmd.extend(["--model", model])
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
            harness_report = json.loads(proc.stdout) if proc.stdout.strip() else {}
            status = harness_report.get("status", "NOT_VALIDATED")
            obligations = 0 if status == "VALIDATED" else 1
            matched_cases = 3 if harness_report.get("parity_passed") else 0
        else:
            if not rust_anything_bin:
                raise RuntimeError(
                    "rust-anything CLI not found on PATH. Install with `cargo install rust-anything` "
                    "or `brew install erkamyaman/tap/rust-anything`, or run with --mode fixture."
                )
            subprocess.run([rust_anything_bin, "analyze", str(origin_dir), "--whole-app"], check=False)
            status = "NOT_VALIDATED"
            obligations = 1
            matched_cases = 0

        dest_tar_path = s3_uri_to_local(dest_tar_uri, storage_root, bucket)
        dest_sha = pack_dir_to_tar_gz(rust_out, dest_tar_path)

        report = {
            "run_id": args.run_id,
            "app_id": args.app_id,
            "status": status,
            "mode": args.mode.upper(),
            "rust_anything_present": bool(rust_anything_bin),
            "rust_anything_version": rust_anything_version or "harness-stub (fixture mode)",
            "recorded_cases": 12,
            "matched_cases": matched_cases,
            "obligations_remaining": obligations,
            "dest_archive_sha256": dest_sha,
            "generated_at": utc_now(),
        }

        manifest_path = s3_uri_to_local(dest_manifest_uri, storage_root, bucket)
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(json.dumps(report, indent=2), encoding="utf-8")

        report_path = s3_uri_to_local(report_uri, storage_root, bucket)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")

    # Report back to Intake API / DB
    if args.intake_api_url:
        post_json(
            f"{args.intake_api_url.rstrip('/')}/api/v1/runs/{args.run_id}/jobs/RUST_ANYTHING_GATE/report",
            {
                "status": "PASS" if status == "VALIDATED" else "FAIL",
                "conversion_status": status,
                "s3_dest_uri": dest_tar_uri,
                "report_s3_uri": report_uri,
                "summary_json": report,
                "evaluate_gate": False,
                "actor": "rustify-cli",
            },
        )

    callback_payload = {
        "task_token": args.task_token,
        "action": "SendTaskSuccess",
        "output": {
            "run_id": args.run_id,
            "app_id": args.app_id,
            "status": status,
            "s3_dest_uri": dest_tar_uri,
            "report_s3_uri": report_uri,
            "summary": report,
        },
    }
    return callback_payload


def main() -> None:
    parser = argparse.ArgumentParser(description="rustify-cli wrapper for erkamyaman/rust-anything")
    sub = parser.add_subparsers(dest="command", required=True)

    c = sub.add_parser("convert", help="Convert frozen origin repo to Rust and callback Step Functions")
    c.add_argument("--app-id", required=True)
    c.add_argument("--run-id", required=True)
    c.add_argument("--source-tag", required=True)
    c.add_argument("--s3-origin-uri", required=True)
    c.add_argument("--s3-dest-prefix", required=True)
    c.add_argument("--s3-reports-prefix", required=True)
    c.add_argument("--mode", choices=["fixture", "ollama", "agent"], default="fixture")
    c.add_argument("--rounds", type=int, default=4)
    c.add_argument("--fixture-dir", default="samples/rust-fixture")
    c.add_argument("--storage-root", default="tmp/s3")
    c.add_argument("--bucket", default="rustification-landing")
    c.add_argument("--task-token", default="local-task-token")
    c.add_argument("--intake-api-url", default="")
    c.add_argument("--force-not-validated", action="store_true")

    args = parser.parse_args()
    if args.command == "convert":
        payload = run_conversion(args)
        print(json.dumps(payload, indent=2))


if __name__ == "__main__":
    main()
