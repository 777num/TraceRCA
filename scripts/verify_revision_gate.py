"""Audit two real source copies with one frozen suite, without paid model calls.

Only the candidate COPY is changed. Both commands use variant=baseline; the
observed regression therefore comes from source bytes, not a demo switch.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    audit_root = root / ".local" / "revision-audit"
    audit_root.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="check-", dir=audit_root)).resolve()
    assert folder.is_relative_to(audit_root.resolve())
    suite = root / "examples" / "suites" / "orders.json"
    for side in ("base", "candidate"):
        shutil.copytree(
            root / "src" / "tracerca",
            folder / side / "tracerca",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
    candidate_file = folder / "candidate" / "tracerca" / "demo.py"
    content = candidate_file.read_text(encoding="utf-8")
    needle = "FROM orders WHERE status = 'delivered'"
    assert needle in content
    candidate_file.write_text(content.replace(needle, "FROM orders", 1), encoding="utf-8")
    exits = {}
    reports = {}
    for side in ("base", "candidate"):
        environment = os.environ.copy()
        environment.update(
            PYTHONPATH=str(folder / side),
            LANGSMITH_TRACING="false",
            LANGCHAIN_TRACING_V2="false",
            TRACERCA_ALLOW_LIVE="false",
        )
        target = folder / f"{side}.json"
        result = subprocess.run(
            [
                sys.executable,
                "-X",
                "utf8",
                "-B",
                "-m",
                "tracerca.cli",
                "suite-run",
                str(suite),
                "--label",
                f"source-{side}",
                "--variant",
                "baseline",
                "--db",
                str(folder / f"{side}.db"),
                "--report",
                str(target),
            ],
            cwd=root,
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
            check=False,
        )
        if not target.exists():
            raise RuntimeError(f"{side} did not produce a report: {result.stderr[-1500:]}")
        exits[side] = result.returncode
        reports[side] = json.loads(target.read_text(encoding="utf-8"))
    comparison_file = folder / "comparison.json"
    compared = subprocess.run(
        [
            sys.executable,
            "-X",
            "utf8",
            "-B",
            "-m",
            "tracerca.cli",
            "compare-reports",
            str(folder / "base.json"),
            str(folder / "candidate.json"),
            "--report",
            str(comparison_file),
        ],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    comparison = json.loads(comparison_file.read_text(encoding="utf-8"))
    different_code = (
        reports["base"]["metadata"]["tracerca_source_sha256"]
        != reports["candidate"]["metadata"]["tracerca_source_sha256"]
    )
    passed = (
        exits == {"base": 0, "candidate": 1}
        and compared.returncode == 1
        and different_code
        and comparison["comparable"]
        and comparison["regressions"] == ["orders-delivered-sales-v1"]
    )
    summary = {
        "experiment": "controlled source edit in an isolated copy; not a real production incident",
        "execution": "two source directories and two Python processes; identical frozen cases",
        "variant_in_both_processes": "baseline",
        "candidate_change": "Removed delivered status filter from candidate copy only",
        "source_fingerprints_differ": different_code,
        "base_source_sha256": reports["base"]["metadata"]["tracerca_source_sha256"],
        "candidate_source_sha256": reports["candidate"]["metadata"]["tracerca_source_sha256"],
        "exit_codes": {**exits, "comparison": compared.returncode},
        "comparison": comparison,
        "passed": passed,
    }
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"Full evidence retained at {folder}", file=sys.stderr)
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
