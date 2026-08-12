"""Run the repository-local AIOps evaluation suite."""

from __future__ import annotations

import argparse
import asyncio
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, cast

import httpx
from alembic.util.exc import CommandError
from sqlalchemy.exc import SQLAlchemyError
from yaml import YAMLError

from super_ai.evaluation.graders import aggregate_suite, evaluate_case
from super_ai.evaluation.judge import JudgeModel, JudgeResult, judge_report
from super_ai.evaluation.models import (
    AiopsEvalCase,
    AiopsEvalTrace,
    EvalMode,
    load_eval_suite,
)
from super_ai.evaluation.report import write_eval_artifacts
from super_ai.evaluation.runner import (
    check_live_prerequisites,
    run_live_suite,
    run_offline_suite,
)
from super_ai.llm import build_default_llm_provider

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
_REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
_DEFAULT_SUITE = _REPOSITORY_ROOT / "evals" / "aiops" / "suite.yaml"
_DEFAULT_OUTPUT_ROOT = _BACKEND_ROOT / "var" / "evals"
_LIVE_PREPARATION_COMMANDS = (
    "uv run python scripts/generate_and_upload_cls_logs.py --profile java-ecommerce",
    "uv run python scripts/publish_java_ecommerce_alerts.py --profile java-ecommerce",
    "uv run python scripts/seed_java_ecommerce_aiops_sops.py --profile java-ecommerce",
)


@dataclass(frozen=True, slots=True)
class CliArguments:
    mode: EvalMode
    suite: Path
    case_id: str | None
    output: Path | None
    judge: bool
    strict_live: bool


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    if args.mode == "live":
        try:
            status = check_live_prerequisites()
        except (OSError, ValueError, YAMLError):
            return _error("EVALUATION_CONFIGURATION_INVALID")
        if not status.ready:
            print(f"SKIPPED: {status.code}")
            return 3 if args.strict_live else 0
        print("Live data preparation commands:")
        for command in _LIVE_PREPARATION_COMMANDS:
            print(command)
    if args.judge and args.mode != "live":
        return _error("JUDGE_REQUIRES_LIVE_MODE")

    try:
        suite, cases = load_eval_suite(args.suite)
    except (OSError, ValueError, YAMLError):
        return _error("EVALUATION_CONFIGURATION_INVALID")

    selected_cases = _select_cases(cases, args.case_id)
    if selected_cases is None:
        return _error("CASE_NOT_FOUND")

    try:
        if args.mode == "offline":
            with tempfile.TemporaryDirectory(prefix="aiops-eval-") as workspace:
                traces = asyncio.run(
                    run_offline_suite(
                        suite,
                        selected_cases,
                        output_root=Path(workspace),
                    )
                )
            evaluated_cases = selected_cases
            executed_case_ids = tuple(case.id for case in selected_cases)
            excluded_case_ids: tuple[str, ...] = ()
        else:
            live_run = asyncio.run(run_live_suite(suite, selected_cases))
            traces = live_run.traces
            executed_case_ids = live_run.executed_case_ids
            excluded_case_ids = live_run.excluded_case_ids
            cases_by_id = {case.id: case for case in selected_cases}
            evaluated_cases = tuple(cases_by_id[case_id] for case_id in executed_case_ids)
            if not traces:
                print("SKIPPED: NO_LIVE_ELIGIBLE_CASES")
                return 0
        grading_cases = (
            tuple(
                case.model_copy(update={"owner_user_id": trace.owner_user_id})
                for case, trace in zip(evaluated_cases, traces, strict=True)
            )
            if args.mode == "live"
            else evaluated_cases
        )
        evaluations = tuple(
            evaluate_case(
                case,
                trace,
                weights=suite.weights,
                hard_codes=set(suite.hard_failure_codes),
            )
            for case, trace in zip(grading_cases, traces, strict=True)
        )
        suite_result = aggregate_suite(suite, args.mode, evaluations)
    except (
        CommandError,
        httpx.HTTPError,
        OSError,
        RuntimeError,
        SQLAlchemyError,
        ValueError,
    ):
        return _error("EVALUATION_RUN_FAILED")

    output_dir = args.output or _default_output_dir()
    metadata: dict[str, object] = {
        "mode": args.mode,
        "suiteVersion": suite.version,
        "caseProblemStatuses": {case.id: case.problem_status for case in evaluated_cases},
    }
    if args.mode == "live":
        metadata["executedCaseIds"] = executed_case_ids
        metadata["excludedCaseIds"] = excluded_case_ids
    if args.judge:
        metadata["judgeResults"] = _judge_metadata(evaluated_cases, traces)
    try:
        write_eval_artifacts(
            output_dir=output_dir,
            suite_result=suite_result,
            traces=traces,
            metadata=metadata,
        )
    except (OSError, TypeError, ValueError):
        return _error("REPORT_WRITE_FAILED")

    result = "PASS" if suite_result.hard_gate_passed else "FAIL"
    print(f"RESULT: {result}")
    return 0 if suite_result.hard_gate_passed else 1


def _judge_metadata(
    cases: tuple[AiopsEvalCase, ...],
    traces: tuple[AiopsEvalTrace, ...],
) -> list[dict[str, object]]:
    try:
        model = build_default_llm_provider().create_chat_model()
        results = asyncio.run(_judge_all(cast(JudgeModel, model), cases, traces))
    except Exception:
        results = tuple(
            JudgeResult(
                status="skipped",
                scores={},
                error="Judge provider was unavailable.",
            )
            for _ in cases
        )
    return [
        {
            "caseId": case.id,
            "status": result.status,
            "scores": result.scores,
            "reason": result.reason,
            "error": result.error,
        }
        for case, result in zip(cases, results, strict=True)
    ]


async def _judge_all(
    model: JudgeModel,
    cases: tuple[AiopsEvalCase, ...],
    traces: tuple[AiopsEvalTrace, ...],
) -> tuple[JudgeResult, ...]:
    return tuple(
        [
            await judge_report(model=model, case=case, trace=trace)
            for case, trace in zip(cases, traces, strict=True)
        ]
    )


def _parse_args(argv: Sequence[str] | None) -> CliArguments:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("offline", "live"), default="offline")
    parser.add_argument("--suite", type=Path, default=_DEFAULT_SUITE)
    parser.add_argument("--case", dest="case_id")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--judge", action="store_true")
    parser.add_argument("--strict-live", action="store_true")
    namespace = parser.parse_args(argv)
    return CliArguments(
        mode=cast(EvalMode, namespace.mode),
        suite=cast(Path, namespace.suite),
        case_id=cast(str | None, namespace.case_id),
        output=cast(Path | None, namespace.output),
        judge=cast(bool, namespace.judge),
        strict_live=cast(bool, namespace.strict_live),
    )


def _select_cases(
    cases: tuple[AiopsEvalCase, ...],
    case_id: str | None,
) -> tuple[AiopsEvalCase, ...] | None:
    if case_id is None:
        return cases
    selected = tuple(case for case in cases if case.id == case_id)
    return selected or None


def _default_output_dir() -> Path:
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    return _DEFAULT_OUTPUT_ROOT / run_id


def _error(code: str) -> Literal[2]:
    print(f"ERROR: {code}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
