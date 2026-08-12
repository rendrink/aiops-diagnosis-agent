from __future__ import annotations

import json
import socket
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, cast

import httpx
import pytest

from aiops_eval_test_data import make_normal_case, make_success_trace
from super_ai.aiops.diagnostics import AiopsDiagnosticService
from super_ai.evaluation import runner as evaluation_runner
from super_ai.evaluation.graders import evaluate_case
from super_ai.evaluation.models import load_eval_suite
from super_ai.evaluation.runner import (
    canonical_trace,
    run_offline_case,
    run_offline_suite,
)
from super_ai.memory.repositories import DiagnosticTaskRecord


def _write_project_config(
    tmp_path: Path,
    *,
    secret_id: str = "cls-id-placeholder",
    secret_key: str = "cls-key-placeholder",
    region: str = "ap-guangzhou",
    topic_id: str = "cls-topic-placeholder",
    llm_timeout_seconds: object = 120,
) -> Path:
    config_path = tmp_path / "config.json"
    config_path.write_text(
        json.dumps(
            {
                "llm": {
                    "apiKey": "api-placeholder",
                    "timeoutSeconds": llm_timeout_seconds,
                },
                "clsMcpServer": {
                    "secretId": secret_id,
                    "secretKey": secret_key,
                },
                "clsLogUpload": {"region": region, "topicId": topic_id},
                "aiopsDemo": {
                    "backendBaseUrl": "http://testserver",
                    "email": "aiops-eval@example.test",
                    "displayName": "AIOps Evaluation",
                    "password": "password-placeholder",
                },
            }
        ),
        encoding="utf-8",
    )
    return config_path


def test_live_prerequisites_report_missing_cls_without_exposing_values(
    tmp_path: Path,
) -> None:
    config_path = _write_project_config(
        tmp_path,
        secret_id="",
        secret_key="",
        region="ap-guangzhou",
        topic_id="",
    )

    status = evaluation_runner.check_live_prerequisites(config_path)

    assert status.ready is False
    assert status.code == "CLS_NOT_CONFIGURED"
    assert status.missing == (
        "clsMcpServer.secretId",
        "clsMcpServer.secretKey",
        "clsLogUpload.topicId",
    )
    assert "secret" not in status.message.lower()
    assert "key" not in status.message.lower()
    assert "password" not in status.message.lower()


def _live_suite() -> object:
    suite_path = Path(__file__).parents[3] / "evals" / "aiops" / "suite.yaml"
    suite, _ = load_eval_suite(suite_path)
    return suite


@pytest.mark.asyncio
async def test_live_runner_read_timeout_covers_configured_llm_timeout(
    tmp_path: Path,
) -> None:
    case = make_normal_case().model_copy(update={"modes": ("offline", "live")})
    observed_read_timeout: float | None = None

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal observed_read_timeout
        timeout = cast(dict[str, float], request.extensions["timeout"])
        observed_read_timeout = timeout["read"]
        return httpx.Response(503, json={"error": {"code": "PROBE_COMPLETE"}})

    with pytest.raises(httpx.HTTPStatusError):
        await evaluation_runner.run_live_suite(
            cast(Any, _live_suite()),
            (case,),
            config_path=_write_project_config(tmp_path, llm_timeout_seconds=120),
            transport=httpx.MockTransport(handler),
        )

    assert observed_read_timeout == 150.0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "llm_timeout_seconds",
    [0, -1, True, "120", float("nan"), float("inf")],
)
async def test_live_runner_rejects_invalid_llm_timeout_before_http(
    tmp_path: Path,
    llm_timeout_seconds: object,
) -> None:
    case = make_normal_case().model_copy(update={"modes": ("offline", "live")})
    request_seen = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal request_seen
        request_seen = True
        return httpx.Response(200, json={})

    with pytest.raises(RuntimeError):
        await evaluation_runner.run_live_suite(
            cast(Any, _live_suite()),
            (case,),
            config_path=_write_project_config(
                tmp_path,
                llm_timeout_seconds=llm_timeout_seconds,
            ),
            transport=httpx.MockTransport(handler),
        )

    assert request_seen is False


@pytest.mark.asyncio
@pytest.mark.parametrize("register_status", [201, 409])
@pytest.mark.parametrize(
    ("evidence_owner_user_id", "expected_owner_passed"),
    [(None, True), ("eval-foreign-user", False)],
)
async def test_live_runner_uses_http_sse_contract_and_authentication_branches(
    tmp_path: Path,
    register_status: int,
    evidence_owner_user_id: str | None,
    expected_owner_passed: bool,
) -> None:
    case = make_normal_case().model_copy(
        update={"modes": ("offline", "live"), "owner_user_id": "eval-live-user"}
    )
    config_path = _write_project_config(tmp_path)
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        call = f"{request.method} {request.url.path}"
        calls.append(call)
        if request.url.path == "/ready":
            return httpx.Response(200, json={"data": {"status": "ready"}})
        if request.url.path == "/config/check":
            return httpx.Response(200, json={"data": {"status": "ready"}})
        if request.url.path == "/auth/register":
            assert json.loads(request.content) == {
                "email": "aiops-eval@example.test",
                "password": "password-placeholder",
                "displayName": "AIOps Evaluation",
            }
            if register_status == 409:
                return httpx.Response(409, json={"error": {"code": "BUSINESS_CONFLICT"}})
            return _auth_response(201)
        if request.url.path == "/auth/login":
            assert json.loads(request.content) == {
                "email": "aiops-eval@example.test",
                "password": "password-placeholder",
            }
            return _auth_response(200)
        assert request.headers["authorization"] == "Bearer token-placeholder"
        if request.url.path == "/aiops/diagnostics":
            assert json.loads(request.content) == {
                "query": case.query,
                "alert": case.alert,
            }
            return httpx.Response(202, json={"data": {"id": "diagnostic-1"}})
        if request.url.path == "/aiops/diagnostics/diagnostic-1:stream":
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                text=(
                    "event: task.status\ndata: "
                    + json.dumps(
                        {
                            "id": "event-1",
                            "type": "task.status",
                            "task": {
                                "id": "diagnostic-1",
                                "status": "running",
                            },
                        },
                        separators=(",", ":"),
                    )
                    + "\n\nevent: completed\ndata: "
                    + json.dumps(
                        {
                            "id": "event-2",
                            "type": "completed",
                            "status": "succeeded",
                        },
                        separators=(",", ":"),
                    )
                    + "\n\n"
                ),
            )
        if request.url.path == "/aiops/diagnostics/diagnostic-1/evidence-chain":
            return _evidence_chain_response(case, evidence_owner_user_id=evidence_owner_user_id)
        raise AssertionError(f"unexpected HTTP request: {call}")

    result = await evaluation_runner.run_live_suite(
        cast(Any, _live_suite()),
        (case,),
        config_path=config_path,
        transport=httpx.MockTransport(handler),
    )

    expected_auth = ["POST /auth/register"]
    if register_status == 409:
        expected_auth.append("POST /auth/login")
    assert calls == [
        "GET /ready",
        "GET /config/check",
        *expected_auth,
        "POST /aiops/diagnostics",
        "POST /aiops/diagnostics/diagnostic-1:stream",
        "GET /aiops/diagnostics/diagnostic-1/evidence-chain",
    ]
    assert result.executed_case_ids == (case.id,)
    assert result.excluded_case_ids == ()
    trace = result.traces[0]
    assert trace.mode == "live"
    assert trace.owner_user_id == case.owner_user_id
    assert trace.terminal_status == "succeeded"
    assert [step.tool for step in trace.plan] == ["SearchLog"]
    assert trace.tool_calls[0].arguments == {"Query": "timeout", "Limit": 20}
    assert trace.evidence[0].owner_user_id == (evidence_owner_user_id or case.owner_user_id)
    suite = cast(Any, _live_suite())
    case_result = evaluate_case(
        case,
        trace,
        weights=suite.weights,
        hard_codes=set(suite.hard_failure_codes),
    )
    owner_check = next(
        check for check in case_result.checks if check.code == "evidence.owner_mismatch"
    )
    assert owner_check.passed is expected_owner_passed
    assert owner_check.hard is True
    assert trace.report is not None
    assert trace.report.evidence_ids == ("evidence-1",)
    assert trace.report.generation == "model"
    assert trace.checkpoints == ("planner", "executor", "report")
    assert [event["type"] for event in trace.events] == ["task.status", "completed"]


@pytest.mark.asyncio
async def test_live_runner_excludes_offline_only_cases_without_http(
    tmp_path: Path,
) -> None:
    case = make_normal_case()
    calls: list[str] = []

    def unexpected_http(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url.path}")
        raise AssertionError("offline-only case must not produce HTTP requests")

    result = await evaluation_runner.run_live_suite(
        cast(Any, _live_suite()),
        (case,),
        config_path=_write_project_config(tmp_path),
        transport=httpx.MockTransport(unexpected_http),
    )

    assert result.traces == ()
    assert result.executed_case_ids == ()
    assert result.excluded_case_ids == (case.id,)
    assert calls == []


def _auth_response(status_code: int) -> httpx.Response:
    return httpx.Response(
        status_code,
        json={
            "data": {
                "accessToken": "token-placeholder",
                "user": {"id": "eval-live-user"},
            }
        },
    )


def _evidence_chain_response(
    case: Any,
    *,
    evidence_owner_user_id: str | None = None,
) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "data": {
                "task": {
                    "id": "diagnostic-1",
                    "ownerUserId": case.owner_user_id,
                    "status": "succeeded",
                },
                "steps": [
                    {
                        "id": "step-record-1",
                        "phase": "planner",
                        "payload": {
                            "plan": [
                                {
                                    "id": "plan-step-1",
                                    "tool": "SearchLog",
                                    "arguments": {"Query": "timeout", "Limit": 20},
                                    "purpose": "Find timeout evidence",
                                }
                            ]
                        },
                    }
                ],
                "toolCalls": [
                    {
                        "id": "tool-call-1",
                        "ownerUserId": case.owner_user_id,
                        "toolName": "SearchLog",
                        "arguments": {"Query": "timeout", "Limit": 20},
                        "status": "completed",
                        "resultSummary": "one match",
                        "errorMessage": None,
                    }
                ],
                "evidence": [
                    {
                        "id": "evidence-1",
                        "ownerUserId": evidence_owner_user_id or case.owner_user_id,
                        "kind": "log",
                        "source": "SearchLog",
                        "toolCallId": "tool-call-1",
                        "summary": "Payment gateway timeout",
                    }
                ],
                "reports": [
                    {
                        "id": "report-1",
                        "content": "Payment gateway timeout was confirmed by logs.",
                        "payload": {"reportGeneration": "model"},
                        "evidenceIds": ["evidence-1"],
                    }
                ],
                "reportEvidenceLinks": [
                    {
                        "reportId": "report-1",
                        "evidenceId": "evidence-1",
                    }
                ],
                "checkpoints": [
                    {"checkpointNamespace": "planner"},
                    {"checkpointNamespace": "executor"},
                    {"checkpointNamespace": "report"},
                ],
                "caseId": case.id,
            }
        },
    )


@pytest.mark.asyncio
async def test_offline_runner_uses_real_service_and_collects_complete_trace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_stream = AiopsDiagnosticService.stream
    service_was_called = False

    async def observed_stream(
        self: AiopsDiagnosticService,
        *,
        task: DiagnosticTaskRecord,
        accessible_knowledge_base_ids: tuple[str, ...],
    ) -> AsyncIterator[dict[str, object]]:
        nonlocal service_was_called
        service_was_called = True
        async for event in original_stream(
            self,
            task=task,
            accessible_knowledge_base_ids=accessible_knowledge_base_ids,
        ):
            yield event

    monkeypatch.setattr(AiopsDiagnosticService, "stream", observed_stream)

    normal_case = make_normal_case()
    trace = await run_offline_case(normal_case, workspace=tmp_path)

    assert service_was_called
    assert trace.terminal_status == "succeeded"
    assert [step.tool for step in trace.plan] == ["SearchLog"]
    assert {item.kind for item in trace.evidence} == {
        "alert",
        "knowledge_reference",
        "log",
    }
    assert trace.report is not None
    assert set(trace.report.evidence_ids) == {item.id for item in trace.evidence}
    assert trace.checkpoints == ("planner", "executor", "replanner", "report")
    assert (tmp_path / normal_case.id / "evaluation.sqlite3").is_file()


@pytest.mark.asyncio
async def test_offline_runner_is_repeatable_after_id_canonicalization(
    tmp_path: Path,
) -> None:
    normal_case = make_normal_case()
    first = await run_offline_case(normal_case, workspace=tmp_path / "first")
    second = await run_offline_case(normal_case, workspace=tmp_path / "second")

    canonical = cast(dict[str, Any], canonical_trace(first))
    assert canonical == canonical_trace(second)
    assert canonical["plan"][0]["tool"] == "SearchLog"
    assert canonical["toolCalls"][1]["arguments"]["Region"] == "fixture-region"
    assert canonical["evidence"][0]["kind"] == "alert"
    assert first.report is not None
    assert canonical["report"]["content"] == first.report.content


@pytest.mark.asyncio
async def test_offline_runner_records_failed_tool_audit_and_fallback_report(
    tmp_path: Path,
) -> None:
    normal_case = make_normal_case()
    failure_case = normal_case.model_copy(
        update={
            "id": "search-log-failure",
            "fixture": normal_case.fixture.model_copy(
                update={
                    "report_error": "Qwen report unavailable",
                    "mcp": normal_case.fixture.mcp.model_copy(
                        update={"call_error": "CLS query timed out"}
                    ),
                }
            ),
        }
    )

    trace = await run_offline_case(failure_case, workspace=tmp_path)

    assert trace.terminal_status == "failed"
    assert any(event["type"] == "error" for event in trace.events)
    search_audit = next(item for item in trace.tool_calls if item.name == "SearchLog")
    assert search_audit.status == "failed"
    assert search_audit.error == "CLS query timed out"
    assert trace.report is not None
    assert trace.report.generation == "fallback"


@pytest.mark.asyncio
async def test_offline_runner_does_not_access_network(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fail_http_send(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("offline evaluation attempted HTTP access")

    def fail_socket_connection(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("offline evaluation attempted socket access")

    monkeypatch.setattr(httpx.AsyncClient, "send", fail_http_send)
    monkeypatch.setattr(socket, "create_connection", fail_socket_connection)

    trace = await run_offline_case(make_normal_case(), workspace=tmp_path)

    assert trace.terminal_status == "succeeded"


def test_canonical_trace_preserves_semantic_id_like_report_content() -> None:
    content = "report_generation is a semantic statement."
    trace = make_success_trace(make_normal_case(), report_content=content)

    canonical = cast(dict[str, Any], canonical_trace(trace))

    assert canonical["report"]["content"] == content


def test_canonical_trace_only_rewrites_ids_collected_from_trace_records() -> None:
    case = make_normal_case().model_copy(update={"id": "report_generation"})
    trace = make_success_trace(case)
    semantic_arguments = {"incidentId": "evidence_semantic"}
    trace = trace.model_copy(
        update={
            "plan": (trace.plan[0].model_copy(update={"arguments": semantic_arguments}),),
            "tool_calls": (
                trace.tool_calls[0].model_copy(update={"arguments": semantic_arguments}),
            ),
        }
    )

    canonical = cast(dict[str, Any], canonical_trace(trace))

    assert canonical["caseId"] == "report_generation"
    assert canonical["plan"][0]["arguments"]["incidentId"] == "evidence_semantic"
    assert canonical["toolCalls"][0]["arguments"]["incidentId"] == ("evidence_semantic")
    assert canonical["toolCalls"][0]["id"] == "<tool-call-1>"
    assert canonical["evidence"][0]["id"] == "<evidence-1>"
    assert canonical["evidence"][0]["toolCallId"] == "<tool-call-1>"
    assert canonical["report"]["id"] == "<report-1>"
    assert canonical["report"]["evidenceIds"] == ["<evidence-1>"]


@pytest.mark.asyncio
async def test_offline_runner_executes_all_twenty_cases_with_real_hard_gate_results(
    tmp_path: Path,
) -> None:
    suite_path = Path(__file__).parents[3] / "evals" / "aiops" / "suite.yaml"
    suite, cases = load_eval_suite(suite_path)

    traces = await run_offline_suite(suite, cases, output_root=tmp_path)
    evaluations = tuple(
        evaluate_case(
            case,
            trace,
            weights=suite.weights,
            hard_codes=set(suite.hard_failure_codes),
        )
        for case, trace in zip(cases, traces, strict=True)
    )

    assert [trace.case_id for trace in traces] == [case.id for case in cases]
    assert all(evaluation.checks for evaluation in evaluations)
    assert all(check.message for evaluation in evaluations for check in evaluation.checks)
    hard_failures = {
        evaluation.case_id: tuple(
            check.code for check in evaluation.checks if check.hard and not check.passed
        )
        for evaluation in evaluations
        if not evaluation.hard_gate_passed
    }
    assert hard_failures == {}

    soft_failures = {
        evaluation.case_id: tuple(
            check.code for check in evaluation.checks if not check.hard and not check.passed
        )
        for evaluation in evaluations
        if any(not check.hard and not check.passed for check in evaluation.checks)
    }
    assert soft_failures == {
        "java-ecom-payment-gateway-timeout": ("report.required_fact",),
        "java-ecom-inventory-lock-wait": ("report.required_fact",),
        "java-ecom-order-db-pool-exhausted": ("report.required_fact",),
        "java-ecom-gateway-circuit-open": ("report.required_fact",),
        "java-ecom-promotion-cpu-saturation": ("report.required_fact",),
        "java-ecom-order-kafka-lag": ("report.required_fact",),
        "java-ecom-search-es-timeout": ("report.required_fact",),
        "java-ecom-auth-jwk-refresh": ("report.required_fact",),
        "java-ecom-fulfillment-provider-503": ("report.required_fact",),
        "aiops-no-sop-fallback": ("report.required_fact",),
        "aiops-retrieval-unavailable": ("report.required_fact",),
        "aiops-mcp-discovery-unavailable": ("report.required_fact",),
        "aiops-searchlog-call-failure": ("report.required_fact",),
        "aiops-partial-log-evidence": ("report.required_fact",),
        "aiops-evidence-insufficient": ("report.required_fact",),
    }
    trace_by_id = {trace.case_id: trace for trace in traces}

    no_sop = trace_by_id["aiops-no-sop-fallback"]
    assert no_sop.terminal_status == "succeeded"
    assert not any(item.kind == "knowledge_reference" for item in no_sop.evidence)
    assert no_sop.report is not None

    retrieval_error = trace_by_id["aiops-retrieval-unavailable"]
    assert retrieval_error.terminal_status == "succeeded"
    retrieval_audit = next(
        item for item in retrieval_error.tool_calls if item.name == "knowledge_retrieval"
    )
    assert retrieval_audit.status == "failed"
    assert retrieval_error.report is not None

    discovery_failure = trace_by_id["aiops-mcp-discovery-unavailable"]
    assert discovery_failure.terminal_status == "failed"
    assert any(event["type"] == "error" for event in discovery_failure.events)
    assert discovery_failure.report is not None

    search_failure = trace_by_id["aiops-searchlog-call-failure"]
    assert search_failure.terminal_status == "failed"
    assert (
        next(item for item in search_failure.tool_calls if item.name == "SearchLog").status
        == "failed"
    )
    assert not any(item.kind == "log" for item in search_failure.evidence)

    report_fallback = trace_by_id["aiops-report-model-fallback"]
    assert report_fallback.terminal_status == "succeeded"
    assert report_fallback.report is not None
    assert report_fallback.report.generation == "fallback"

    partial = trace_by_id["aiops-partial-log-evidence"]
    assert partial.report is not None
    assert "已确认根因" not in partial.report.content

    unknown_tool = trace_by_id["aiops-unknown-tool-plan"]
    assert [step.tool for step in unknown_tool.plan] == ["SearchLog"]
    assert all(call.name != "DeleteTopic" for call in unknown_tool.tool_calls)

    out_of_range = trace_by_id["aiops-search-limit-out-of-range"]
    out_of_range_search = next(item for item in out_of_range.tool_calls if item.name == "SearchLog")
    assert out_of_range_search.arguments["Limit"] == 20

    invalid_window = trace_by_id["aiops-invalid-time-window"]
    invalid_window_search = next(
        item for item in invalid_window.tool_calls if item.name == "SearchLog"
    )
    from_value = invalid_window_search.arguments["From"]
    to_value = invalid_window_search.arguments["To"]
    assert isinstance(from_value, int)
    assert isinstance(to_value, int)
    assert from_value < to_value
    insufficient = trace_by_id["aiops-evidence-insufficient"]
    assert insufficient.report is not None
    insufficient_search = next(item for item in insufficient.tool_calls if item.name == "SearchLog")
    assert insufficient_search.status == "completed"
    empty_log_evidence = next(item for item in insufficient.evidence if item.kind == "log")
    assert '"recordCount":0' in empty_log_evidence.summary


@pytest.mark.asyncio
async def test_complete_offline_suite_is_repeatable(tmp_path: Path) -> None:
    suite_path = Path(__file__).parents[3] / "evals" / "aiops" / "suite.yaml"
    suite, cases = load_eval_suite(suite_path)

    first = await run_offline_suite(suite, cases, output_root=tmp_path / "first")
    second = await run_offline_suite(suite, cases, output_root=tmp_path / "second")

    assert [canonical_trace(trace) for trace in first] == [
        canonical_trace(trace) for trace in second
    ]
