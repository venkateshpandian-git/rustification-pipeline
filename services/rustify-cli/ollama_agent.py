#!/usr/bin/env python3
"""
Local Ollama / Qwen agent harness for `rust-anything` and `rustify-cli`.

Supports two usage patterns (100% air-gapped, zero cloud API cost):
  1. As a `rust-anything go --agent` stdin adapter:
       rust-anything go --agent "python3 services/rustify-cli/ollama_agent.py" -- <cmd>
     Reads the prompt on stdin, calls local Ollama, extracts Rust code, and writes
     `src/port.rs` if present in the working directory (otherwise prints to stdout).

  2. Standalone iterative Java/.NET -> Rust converter with compile + parity repair loop:
       python3 services/rustify-cli/ollama_agent.py \
         --convert-file samples/legacy-app/QuoteService.java \
         --out /tmp/qwen-rust-out \
         --model qwen2.5:1.5b \
         --rounds 4
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

DEFAULT_OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
DEFAULT_MODEL = os.environ.get("OLLAMA_MODEL", "")


def detect_ollama_model(ollama_url: str = DEFAULT_OLLAMA_URL) -> str:
    """Auto-select a local Ollama model (prefers qwen coder/chat, else first available)."""
    try:
        with urllib.request.urlopen(f"{ollama_url.rstrip('/')}/api/tags", timeout=5) as resp:
            models = [m["name"] for m in json.loads(resp.read().decode("utf-8")).get("models", [])]
    except Exception:
        models = []
    if not models:
        return "qwen2.5:1.5b"
    for pref in ("qwen2.5-coder", "qwen", "llama3.1", "llama"):
        for m in models:
            if pref in m.lower():
                return m
    return models[0]


def ollama_chat(model: str, messages: List[Dict[str, str]], ollama_url: str = DEFAULT_OLLAMA_URL, timeout: int = 180) -> str:
    payload = {
        "model": model,
        "messages": messages,
        "stream": False,
        "options": {"temperature": 0.1, "num_predict": 2048},
    }
    req = urllib.request.Request(
        f"{ollama_url.rstrip('/')}/api/chat",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data.get("message", {}).get("content", "")


def extract_rust_code(text: str) -> str:
    blocks = re.findall(r"```(?:rust|rs)?\s*\n(.*?)```", text, flags=re.S | re.I)
    if blocks:
        # Pick the largest fenced block containing `fn `
        rust_blocks = [b.strip() for b in blocks if "fn " in b]
        if rust_blocks:
            return max(rust_blocks, key=len)
        return max((b.strip() for b in blocks), key=len)
    return text.strip()


def run_stdin_agent_mode(model: str, ollama_url: str) -> int:
    prompt = sys.stdin.read()
    if not prompt.strip():
        print("Empty prompt received on stdin", file=sys.stderr)
        return 1
    reply = ollama_chat(
        model=model,
        ollama_url=ollama_url,
        messages=[
            {
                "role": "system",
                "content": "You are an expert Rust migration engineer. Reply ONLY with a single fenced ```rust code block. Do not use unsafe code.",
            },
            {"role": "user", "content": prompt},
        ],
    )
    code = extract_rust_code(reply)
    port_path = Path.cwd() / "src" / "port.rs"
    if port_path.parent.is_dir():
        port_path.write_text(code + "\n", encoding="utf-8")
        print(f"Wrote {len(code.splitlines())} lines to {port_path}")
    else:
        print(code)
    return 0


def check_parity_cases(bin_path: Path) -> Tuple[bool, List[str]]:
    cases = [
        ("100.00", "gold", {"amount": 100.0, "tier": "gold", "discount": 15.0, "total": 85.0}),
        ("200.00", "silver", {"amount": 200.0, "tier": "silver", "discount": 20.0, "total": 180.0}),
        ("50.00", "standard", {"amount": 50.0, "tier": "standard", "discount": 0.0, "total": 50.0}),
    ]
    failures = []
    for amt, tier, expected in cases:
        proc = subprocess.run([str(bin_path), "--quote", amt, tier], capture_output=True, text=True, timeout=5)
        if proc.returncode != 0:
            failures.append(f"case ({amt}, {tier}) exited {proc.returncode}: {proc.stderr.strip()}")
            continue
        raw = proc.stdout.strip()
        try:
            got = json.loads(raw)
        except json.JSONDecodeError:
            failures.append(f"case ({amt}, {tier}) invalid JSON: {raw!r}")
            continue
        for k, exp_v in expected.items():
            gv = got.get(k)
            if isinstance(exp_v, float):
                if not isinstance(gv, (int, float)) or abs(float(gv) - exp_v) > 1e-6:
                    failures.append(f"case ({amt}, {tier}) field '{k}': got {gv!r}, expected {exp_v!r}")
            elif str(gv).lower() != str(exp_v).lower():
                failures.append(f"case ({amt}, {tier}) field '{k}': got {gv!r}, expected {exp_v!r}")
    return len(failures) == 0, failures


def convert_file_loop(
    source_file: Path,
    out_dir: Path,
    model: str,
    ollama_url: str,
    rounds: int = 4,
) -> Dict[str, Any]:
    source_code = source_file.read_text(encoding="utf-8")
    out_dir.mkdir(parents=True, exist_ok=True)
    src_dir = out_dir / "src"
    src_dir.mkdir(exist_ok=True)
    main_rs = src_dir / "main.rs"

    # Gather real rust-anything analysis context if available
    analysis_note = ""
    ra_bin = shutil.which("rust-anything")
    if ra_bin:
        proc = subprocess.run([ra_bin, "analyze", str(source_file.parent)], capture_output=True, text=True)
        if proc.returncode == 0:
            analysis_note = proc.stdout[:1800]

    system_prompt = (
        "You are an expert Java-to-Rust migration engineer. "
        "Output ONLY one valid, self-contained Rust source file inside a ```rust ... ``` block. "
        "Strict rules:\n"
        "1. First line MUST be `#![forbid(unsafe_code)]`.\n"
        "2. Use ONLY Rust `std` (NO external crates).\n"
        "3. Must compile cleanly with `rustc --edition 2021`.\n"
        "4. Handle CLI arguments: `--quote <amount> <tier>` and print exactly one line of JSON:\n"
        '   {"amount":100.00,"tier":"gold","discount":15.00,"total":85.00,"runtime":"rust-static"}\n'
        "5. Discount rates: gold=0.15, silver=0.10, anything else=0.0. Round discount and total to 2 decimals using `(x * 100.0).round() / 100.0`.\n"
        "6. Normalize tier to lowercase (`tier.to_ascii_lowercase()`).\n"
        "7. Format floats with `{:.2}`."
    )
    user_prompt = (
        f"Convert the following source file (`{source_file.name}`) into a standalone Rust CLI (`src/main.rs`).\n\n"
        f"Source code:\n```\n{source_code}\n```\n"
    )
    if analysis_note:
        user_prompt += f"\n`rust-anything analyze` context:\n{analysis_note}\n"

    messages: List[Dict[str, str]] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]

    history = []
    compiled = False
    parity_passed = False
    unsafe_free = False
    last_code = ""
    last_errors: List[str] = []

    with tempfile.TemporaryDirectory(prefix="ollama-rust-") as tmp:
        bin_path = Path(tmp) / "converted_bin"
        for rnd in range(1, rounds + 1):
            reply = ollama_chat(model=model, messages=messages, ollama_url=ollama_url)
            code = extract_rust_code(reply)
            last_code = code
            main_rs.write_text(code + "\n", encoding="utf-8")

            has_forbid = "#![forbid(unsafe_code)]" in code
            has_unsafe = bool(re.search(r"\bunsafe\s*(\{|fn\b|impl\b|trait\b)", code))
            unsafe_free = has_forbid and not has_unsafe

            comp = subprocess.run(
                ["rustc", "--edition", "2021", str(main_rs), "-o", str(bin_path)],
                capture_output=True, text=True, timeout=60,
            )
            if comp.returncode != 0:
                compiled = False
                err_msg = comp.stderr.strip()[:1200]
                last_errors = [err_msg]
                history.append({"round": rnd, "compiled": False, "parity_passed": False, "unsafe_free": unsafe_free, "error": err_msg[:300]})
                messages.append({"role": "assistant", "content": f"```rust\n{code}\n```"})
                messages.append({"role": "user", "content": f"`rustc` failed to compile with:\n{err_msg}\nFix it and return ONLY the corrected ```rust code block."})
                continue

            compiled = True
            if not unsafe_free:
                last_errors = ["Missing #![forbid(unsafe_code)] or contains unsafe block"]
                history.append({"round": rnd, "compiled": True, "parity_passed": False, "unsafe_free": False, "error": last_errors[0]})
                messages.append({"role": "assistant", "content": f"```rust\n{code}\n```"})
                messages.append({"role": "user", "content": "Add `#![forbid(unsafe_code)]` at the top and remove any `unsafe` code. Return ONLY the ```rust block."})
                continue

            parity_ok, failures = check_parity_cases(bin_path)
            if parity_ok:
                parity_passed = True
                last_errors = []
                history.append({"round": rnd, "compiled": True, "parity_passed": True, "unsafe_free": True})
                break

            parity_passed = False
            last_errors = failures
            history.append({"round": rnd, "compiled": True, "parity_passed": False, "unsafe_free": True, "error": "; ".join(failures)[:300]})
            messages.append({"role": "assistant", "content": f"```rust\n{code}\n```"})
            messages.append({"role": "user", "content": f"Parity check failed:\n" + "\n".join(failures) + "\nFix and return ONLY the corrected ```rust block."})

    # Write minimal Cargo.toml alongside generated src/main.rs
    (out_dir / "Cargo.toml").write_text(
        '[package]\nname = "rust-ollama-port"\nversion = "0.1.0"\nedition = "2021"\n',
        encoding="utf-8",
    )

    return {
        "model": model,
        "ollama_url": ollama_url,
        "source_file": str(source_file),
        "out_dir": str(out_dir),
        "status": "VALIDATED" if (compiled and parity_passed and unsafe_free) else "NOT_VALIDATED",
        "rounds_used": len(history),
        "max_rounds": rounds,
        "compiled": compiled,
        "parity_passed": parity_passed,
        "unsafe_free": unsafe_free,
        "rust_lines": len(last_code.splitlines()),
        "last_errors": last_errors,
        "history": history,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Local Ollama/Qwen harness for rust-anything & rustify-cli")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--ollama-url", default=DEFAULT_OLLAMA_URL)
    parser.add_argument("--convert-file", help="Run standalone Java/.NET -> Rust conversion loop on this file")
    parser.add_argument("--out", default="/tmp/qwen-rust-port", help="Output directory for converted Rust crate")
    parser.add_argument("--rounds", type=int, default=4)
    args = parser.parse_args()

    if not args.model:
        args.model = detect_ollama_model(args.ollama_url)
    if args.convert_file:
        report = convert_file_loop(
            source_file=Path(args.convert_file),
            out_dir=Path(args.out),
            model=args.model,
            ollama_url=args.ollama_url,
            rounds=args.rounds,
        )
        print(json.dumps(report, indent=2))
        raise SystemExit(0 if report["status"] == "VALIDATED" else 1)

    raise SystemExit(run_stdin_agent_mode(model=args.model, ollama_url=args.ollama_url))


if __name__ == "__main__":
    main()
