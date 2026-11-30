"""Command-line delivery uses the same service as the web application."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
from pathlib import Path

from tracerca.models import Assertion, EvaluationRun, TraceRun
from tracerca.regression import compare_evaluations
from tracerca.service import Service, Settings
from tracerca.storage import Store


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description="TraceRCA: evidence, diagnosis and regression gates")
    commands = root.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="Start the local API and dashboard")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--db")
    for name in ("demo", "gate-demo"):
        command = commands.add_parser(name, help="Fresh offline baseline/candidate demonstration")
        command.add_argument("--db")
        command.add_argument(
            "--variant",
            choices=["baseline", "regressed"],
            default="baseline" if name == "gate-demo" else "regressed",
        )
        command.add_argument("--report", help="Write JSON evidence and comparison")
    capture = commands.add_parser("capture", help="Capture an actual demo or RelyQuery execution")
    capture.add_argument("--runner", choices=["demo", "relyquery"], default="demo")
    capture.add_argument("--scenario", default="success")
    capture.add_argument("--variant", choices=["baseline", "regressed"], default="baseline")
    capture.add_argument("--question")
    capture.add_argument(
        "--live", action="store_true", help="Explicitly authorizes paid RelyQuery calls"
    )
    capture.add_argument("--provider", default="deepseek")
    capture.add_argument("--relyquery-path")
    capture.add_argument("--db")
    ingest = commands.add_parser("import", help="Import a JSON trace without executing it")
    ingest.add_argument("file", type=Path)
    ingest.add_argument("--format", choices=["tracerca", "relyquery"], default="relyquery")
    ingest.add_argument("--db")
    for name in ("diagnose", "export", "replay"):
        command = commands.add_parser(name)
        command.add_argument("run_id")
        command.add_argument("--db")
        if name == "diagnose":
            command.add_argument("--use-llm", action="store_true")
        elif name == "export":
            command.add_argument("--output", type=Path)
        else:
            command.add_argument("--mode", choices=["recorded", "rerun"], default="recorded")
            command.add_argument("--variant", choices=["baseline", "regressed"], default="baseline")
    create = commands.add_parser("case-create")
    create.add_argument("run_id")
    create.add_argument("--name", required=True)
    create.add_argument(
        "--assertions", type=Path, required=True, help="JSON array of explicit assertions"
    )
    create.add_argument("--db")
    approve = commands.add_parser("case-approve")
    approve.add_argument("case_id")
    approve.add_argument("--reviewer", required=True)
    approve.add_argument("--expected-revision", type=int)
    approve.add_argument("--db")
    evaluate = commands.add_parser("evaluate")
    evaluate.add_argument("--case", dest="case_ids", action="append", required=True)
    evaluate.add_argument("--label", required=True)
    evaluate.add_argument("--variant", choices=["baseline", "regressed"], default="baseline")
    evaluate.add_argument("--db")
    evaluate.add_argument("--live", action="store_true")
    evaluate.add_argument("--relyquery-path")
    evaluate.add_argument("--report", type=Path)
    compare = commands.add_parser("compare")
    compare.add_argument("--baseline", required=True)
    compare.add_argument("--candidate", required=True)
    compare.add_argument("--db")
    compare.add_argument("--report", type=Path)
    compare_reports = commands.add_parser(
        "compare-reports", help="Compare actual evaluations from two code checkouts"
    )
    compare_reports.add_argument("baseline_report", type=Path)
    compare_reports.add_argument("candidate_report", type=Path)
    compare_reports.add_argument("--report", type=Path, required=True)
    suite = commands.add_parser(
        "suite-run", help="Run a versioned approved suite with this checkout's current code"
    )
    suite.add_argument("suite", type=Path)
    suite.add_argument("--label", required=True)
    suite.add_argument("--variant", choices=["baseline", "regressed"], default="baseline")
    suite.add_argument("--report", type=Path, required=True)
    suite.add_argument("--db")
    suite.add_argument("--relyquery-path")
    suite.add_argument("--live", action="store_true")
    export_suite = commands.add_parser(
        "suite-export", help="Export approved cases for review and CI"
    )
    export_suite.add_argument("--case", dest="case_ids", action="append", required=True)
    export_suite.add_argument("--name", required=True)
    export_suite.add_argument("--description", default="")
    export_suite.add_argument("--output", type=Path, required=True)
    export_suite.add_argument("--db")
    cases = commands.add_parser("list-cases", help="List stored case IDs and review states")
    cases.add_argument("--db")
    commands.add_parser("self-check", help="Verify storage, actual runners and both gate outcomes")
    benchmark = commands.add_parser(
        "benchmark-demo", help="Evaluate rules on labelled synthetic observations"
    )
    benchmark.add_argument("--report", type=Path, default=Path(".local/benchmark.json"))
    return root


def write_report(path: str | Path, content: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(content, ensure_ascii=False, indent=2), encoding="utf-8")


def comparison_markdown(comparison: dict, baseline: dict, candidate: dict) -> str:
    before = {item["case_id"]: item for item in baseline["results"]}
    after = {item["case_id"]: item for item in candidate["results"]}
    lines = [
        "# TraceRCA regression gate",
        "",
        f"Gate: **{comparison['gate']}**",
        "",
        "Offline results verify engineering contracts, not live-model accuracy.",
        "",
        "| Case | Baseline | Candidate | Change |",
        "|---|---|---|---|",
    ]
    for key in sorted(before.keys() | after.keys()):
        left, right = before.get(key), after.get(key)
        change = (
            "regression"
            if key in comparison["regressions"]
            else "improvement"
            if key in comparison["improvements"]
            else "unchanged"
        )
        lines.append(
            f"| {key} | {left['passed'] if left else 'missing'} | {right['passed'] if right else 'missing'} | {change} |"
        )
    if comparison["reasons"]:
        lines.extend(
            ["", "Comparison limitations:", *[f"- {item}" for item in comparison["reasons"]]]
        )
    return "\n".join(lines) + "\n"


async def dispatch(args, service: Service) -> tuple[dict, int]:
    if args.command == "list-cases":
        return service.store.list_cases(), 0
    if args.command == "suite-export":
        from tracerca.suite import export_suite

        suite = export_suite(
            service.store, args.case_ids, args.output, name=args.name, description=args.description
        )
        return suite.model_dump(mode="json"), 0
    if args.command == "suite-run":
        from tracerca.suite import install_suite, load_suite

        suite = load_suite(args.suite)
        cases = install_suite(service.store, suite)
        evaluation = await service.evaluate(
            [case.id for case in cases],
            label=args.label,
            variant=args.variant,
            allow_live=args.live,
        )
        value = evaluation.model_dump(mode="json")
        write_report(args.report, value)
        return value, 0 if all(item.passed for item in evaluation.results) else 1
    if args.command in {"demo", "gate-demo"}:
        result = await service.seed_demo(candidate_variant=args.variant)
        result["baseline"] = service.store.get_evaluation(result["baseline_id"]).model_dump(
            mode="json"
        )
        result["candidate"] = service.store.get_evaluation(result["candidate_id"]).model_dump(
            mode="json"
        )
        if args.report:
            write_report(args.report, result)
            markdown = Path(args.report).with_suffix(".md")
            markdown.write_text(
                comparison_markdown(result["comparison"], result["baseline"], result["candidate"]),
                encoding="utf-8",
            )
        gate = result["comparison"]["gate"]
        code = (
            (0 if gate == "pass" else 1 if gate == "fail" else 2)
            if args.command == "gate-demo"
            else 0
        )
        return result, code
    if args.command == "capture":
        if args.live and args.runner != "relyquery":
            raise ValueError("Live capture is supported only by the RelyQuery adapter")
        config = {"runner": args.runner, "scenario": args.scenario}
        if args.live:
            config.update(mode="live", provider=args.provider)
        run = await service.capture(
            config, question=args.question, variant=args.variant, allow_live=args.live
        )
        return run.model_dump(mode="json"), 0
    if args.command == "import":
        content = json.loads(args.file.read_text(encoding="utf-8-sig"))
        if args.format == "relyquery":
            from tracerca.adapters.relyquery import import_relyquery

            run = import_relyquery(content)
        else:
            run = TraceRun.model_validate(content)
        return service.ingest(run, external=args.format == "tracerca").model_dump(mode="json"), 0
    if args.command == "diagnose":
        return (await service.diagnose(args.run_id, use_llm=args.use_llm)).model_dump(
            mode="json"
        ), 0
    if args.command == "export":
        value = service.store.get_run(args.run_id).model_dump(mode="json")
        if args.output:
            write_report(args.output, value)
        return value, 0
    if args.command == "replay":
        return (await service.replay(args.run_id, mode=args.mode, variant=args.variant)).model_dump(
            mode="json"
        ), 0
    if args.command == "case-create":
        assertions = [
            Assertion.model_validate(item)
            for item in json.loads(args.assertions.read_text(encoding="utf-8-sig"))
        ]
        case = service.create_case(args.run_id, name=args.name, assertions=assertions)
        return case.model_dump(mode="json"), 0
    if args.command == "case-approve":
        return service.approve_case(
            args.case_id, args.reviewer, expected_revision=args.expected_revision
        ).model_dump(mode="json"), 0
    if args.command == "evaluate":
        evaluation = await service.evaluate(
            args.case_ids, label=args.label, variant=args.variant, allow_live=args.live
        )
        if args.report:
            write_report(args.report, evaluation.model_dump(mode="json"))
        return evaluation.model_dump(mode="json"), 0 if all(
            item.passed for item in evaluation.results
        ) else 1
    if args.command == "compare":
        value = service.compare(args.baseline, args.candidate).model_dump(mode="json")
        if args.report:
            write_report(args.report, value)
        return value, 0 if value["gate"] == "pass" else 1
    raise ValueError("Unsupported command")


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    settings = Settings.from_env()
    if getattr(args, "db", None):
        settings.db_path = args.db
    if getattr(args, "relyquery_path", None):
        settings.relyquery_path = args.relyquery_path
    if getattr(args, "live", False):
        settings.allow_live = True
    if args.command == "serve":
        import uvicorn

        from tracerca.api import create_app

        uvicorn.run(create_app(settings), host=args.host, port=args.port)
        return 0
    if args.command == "compare-reports":
        try:
            baseline = EvaluationRun.model_validate_json(
                args.baseline_report.read_text(encoding="utf-8-sig")
            )
            candidate = EvaluationRun.model_validate_json(
                args.candidate_report.read_text(encoding="utf-8-sig")
            )
            comparison = compare_evaluations(baseline, candidate).model_dump(mode="json")
            write_report(args.report, comparison)
            args.report.with_suffix(".md").write_text(
                comparison_markdown(
                    comparison, baseline.model_dump(mode="json"), candidate.model_dump(mode="json")
                ),
                encoding="utf-8",
            )
            print(json.dumps(comparison, ensure_ascii=False, indent=2))
            return 0 if comparison["gate"] == "pass" else 1 if comparison["gate"] == "fail" else 2
        except (ValueError, OSError) as exc:
            print(json.dumps({"error": type(exc).__name__}, ensure_ascii=False), file=sys.stderr)
            return 2
    if args.command == "benchmark-demo":
        from tracerca.benchmark import benchmark, build_demo_benchmark

        result = benchmark(asyncio.run(build_demo_benchmark()))
        write_report(args.report, result)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if args.command == "self-check":
        with tempfile.TemporaryDirectory(prefix="tracerca-selfcheck-") as folder:
            database = Store(Path(folder) / "check.db")
            service = Service(database, settings)
            try:
                good = asyncio.run(service.seed_demo(candidate_variant="baseline"))
                bad = asyncio.run(service.seed_demo(candidate_variant="regressed"))
                result = {
                    "baseline_gate": good["comparison"]["gate"],
                    "regressed_gate": bad["comparison"]["gate"],
                    "regressions": bad["comparison"]["regressions"],
                    "stats": database.stats(),
                }
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return (
                    0
                    if result["baseline_gate"] == "pass" and result["regressed_gate"] == "fail"
                    else 1
                )
            finally:
                database.close()
    temporary = None
    if args.command in {"gate-demo", "suite-run"} and not args.db:
        temporary = tempfile.TemporaryDirectory(prefix="tracerca-gate-")
        settings.db_path = str(Path(temporary.name) / "gate.db")
    database = Store(settings.db_path)
    try:
        value, exit_code = asyncio.run(dispatch(args, Service(database, settings)))
        print(json.dumps(value, ensure_ascii=False, indent=2))
        return exit_code
    except (ValueError, LookupError, OSError, ImportError, RuntimeError) as exc:
        from tracerca.capture import sanitize

        print(
            json.dumps(
                {"error": type(exc).__name__, "detail": sanitize(str(exc))}, ensure_ascii=False
            ),
            file=sys.stderr,
        )
        return 2
    finally:
        database.close()
        if temporary:
            temporary.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
