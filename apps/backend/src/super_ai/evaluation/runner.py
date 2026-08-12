"""Deterministic offline execution for AIOps evaluation cases."""

from __future__ import annotations

import asyncio
import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic
from typing import TypeGuard, cast
from uuid import uuid4

import httpx
from alembic import command
from alembic.config import Config

from super_ai.aiops.diagnostics import AiopsDiagnosticService
from super_ai.aiops.fixtures import (
    build_java_ecommerce_sop_documents,
    generate_java_ecommerce_incident_logs,
)
from super_ai.llm import LlmProvider
from super_ai.mcp_client import LocalMcpClient, McpClientError, McpToolDefinition
from super_ai.memory.database import create_memory_engine, create_memory_session_factory
from super_ai.memory.repositories import MemoryRepositories
from super_ai.memory.sqlite import create_sqlite_memory_repositories
from super_ai.project_config import load_project_config
from super_ai.retrieval import (
    KnowledgeRetrievalCitationSource,
    KnowledgeRetrievalError,
    KnowledgeRetrievalHit,
    KnowledgeRetrievalTool,
    KnowledgeRetrievalToolInput,
    KnowledgeRetrievalToolResult,
)

from .models import (
    AiopsEvalCase,
    AiopsEvalSuite,
    AiopsEvalTrace,
    EvalEvidence,
    EvalPlanStep,
    EvalReport,
    EvalToolCall,
)

EVAL_NOW = datetime(2026, 8, 7, tzinfo=timezone.utc)

_BACKEND_ROOT = Path(__file__).resolve().parents[3]

_TIMESTAMP_KEYS = {
    "completedAt",
    "createdAt",
    "endsAt",
    "From",
    "startedAt",
    "startsAt",
    "timestamp",
    "To",
    "updatedAt",
    "uploadedAt",
}


_LIVE_REQUIRED_PATHS = (
    "llm.apiKey",
    "clsMcpServer.secretId",
    "clsMcpServer.secretKey",
    "clsLogUpload.region",
    "clsLogUpload.topicId",
    "aiopsDemo.backendBaseUrl",
    "aiopsDemo.email",
    "aiopsDemo.displayName",
    "aiopsDemo.password",
)


@dataclass(frozen=True, slots=True)
class LivePrerequisiteStatus:
    ready: bool
    code: str
    missing: tuple[str, ...]
    message: str


@dataclass(frozen=True, slots=True)
class LiveSuiteRun:
    traces: tuple[AiopsEvalTrace, ...]
    executed_case_ids: tuple[str, ...]
    excluded_case_ids: tuple[str, ...]


def check_live_prerequisites(
    config_path: Path | str | None = None,
) -> LivePrerequisiteStatus:
    config = load_project_config(config_path)
    missing = tuple(path for path in _LIVE_REQUIRED_PATHS if not _configured_value(config, path))
    if missing:
        return LivePrerequisiteStatus(
            ready=False,
            code="CLS_NOT_CONFIGURED",
            missing=missing,
            message=f"Live prerequisites are incomplete ({len(missing)} fields).",
        )
    return LivePrerequisiteStatus(
        ready=True,
        code="READY",
        missing=(),
        message="Live prerequisites are ready.",
    )


def _configured_value(config: Mapping[str, object], path: str) -> bool:
    value: object = config
    for part in path.split("."):
        if not _is_string_object_dict(value):
            return False
        value = value.get(part)
    return isinstance(value, str) and bool(value.strip())


def _is_string_object_dict(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


class FixtureChatModel:
    def __init__(self, case: AiopsEvalCase) -> None:
        self._case = case

    async def ainvoke(self, input: object) -> object:
        prompt = str(input)
        if "AIOps 诊断报告生成器" in prompt:
            if self._case.fixture.report_error is not None:
                raise RuntimeError(self._case.fixture.report_error)
            return self._case.fixture.report_response or _fixture_report(self._case)
        return self._case.fixture.planner_response


class FixtureLlmProvider:
    def __init__(self, case: AiopsEvalCase) -> None:
        self._model = FixtureChatModel(case)

    def create_chat_model(self) -> FixtureChatModel:
        return self._model


class FixtureMcpClient:
    def __init__(self, case: AiopsEvalCase) -> None:
        self._case = case
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def discover_tools(self) -> list[McpToolDefinition]:
        error = self._case.fixture.mcp.discovery_error
        if error is not None:
            raise McpClientError(error)
        return [
            McpToolDefinition(
                name=name,
                description=f"fixture tool {name}",
                input_schema={"type": "object"},
            )
            for name in self._case.fixture.mcp.available_tools
        ]

    async def call_tool(self, name: str, arguments: dict[str, object]) -> object:
        self.calls.append((name, arguments))
        error = self._case.fixture.mcp.call_error
        if error is not None:
            raise McpClientError(error)
        if self._case.fixture.mcp.output:
            return self._case.fixture.mcp.output
        return _fixture_log_output(self._case)


class FixtureRetrievalTool:
    def __init__(self, case: AiopsEvalCase) -> None:
        self._case = case

    async def run(
        self,
        input: KnowledgeRetrievalToolInput,
        *,
        owner_user_id: str,
        accessible_knowledge_base_ids: Sequence[str],
    ) -> KnowledgeRetrievalToolResult:
        mode = self._case.fixture.retrieval_mode
        top_k = input.top_k or 3
        if mode == "error":
            raise KnowledgeRetrievalError(
                code="SYSTEM_UNAVAILABLE",
                message="Fixture retrieval unavailable.",
            )
        if mode == "empty":
            return KnowledgeRetrievalToolResult(
                query=input.query,
                top_k=top_k,
                results=[],
                citations=[],
            )

        document = next(
            (
                item
                for item in build_java_ecommerce_sop_documents()
                if item.incident_id == self._case.fixture.incident_id
            ),
            None,
        )
        if document is None or not accessible_knowledge_base_ids:
            return KnowledgeRetrievalToolResult(
                query=input.query,
                top_k=top_k,
                results=[],
                citations=[],
            )

        knowledge_base_id = accessible_knowledge_base_ids[0]
        chunk_id = f"fixture-chunk:{document.sop_id}"
        document_id = f"fixture-document:{document.sop_id}"
        metadata: dict[str, object] = {
            "fixture": "java-ecommerce",
            "incidentId": document.incident_id,
            "sopId": document.sop_id,
        }
        hit = KnowledgeRetrievalHit(
            chunk_id=chunk_id,
            document_id=document_id,
            knowledge_base_id=knowledge_base_id,
            owner_user_id=owner_user_id,
            tenant_id=owner_user_id,
            content=document.content,
            source=document.filename,
            metadata=metadata,
            score=1.0,
            vector_rank=1,
            bm25_rank=1,
            rerank_rank=1,
            vector_score=1.0,
            bm25_score=1.0,
            rrf_score=1.0,
            rerank_score=1.0,
        )
        citation = KnowledgeRetrievalCitationSource(
            id=f"fixture-citation:{document.sop_id}",
            title=f"{document.sop_id} SOP",
            source_type="knowledge",
            chunk_id=chunk_id,
            document_id=document_id,
            knowledge_base_id=knowledge_base_id,
            source=document.filename,
            metadata=metadata,
            score=1.0,
            excerpt=document.content[:500],
            knowledge_type="sop",
            vector_rank=1,
            bm25_rank=1,
            rerank_rank=1,
            vector_score=1.0,
            bm25_score=1.0,
            rrf_score=1.0,
            rerank_score=1.0,
        )
        return KnowledgeRetrievalToolResult(
            query=input.query,
            top_k=top_k,
            results=[hit],
            citations=[citation],
        )


async def run_live_suite(
    suite: AiopsEvalSuite,
    cases: Sequence[AiopsEvalCase],
    *,
    config_path: Path | str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> LiveSuiteRun:
    if not suite.id:
        raise ValueError("evaluation suite id is required")
    eligible = tuple(case for case in cases if "live" in case.modes)
    excluded = tuple(case.id for case in cases if "live" not in case.modes)
    if not eligible:
        return LiveSuiteRun(traces=(), executed_case_ids=(), excluded_case_ids=excluded)
    if not check_live_prerequisites(config_path).ready:
        raise RuntimeError("Live evaluation prerequisites are incomplete.")

    config = load_project_config(config_path)
    aiops_config = _required_mapping(config.get("aiopsDemo"))
    base_url = _required_api_string(aiops_config.get("backendBaseUrl")).rstrip("/")
    async with httpx.AsyncClient(
        base_url=base_url,
        timeout=_live_http_timeout(config),
        transport=transport,
    ) as client:
        for endpoint in ("/ready", "/config/check"):
            response = await client.get(endpoint)
            response.raise_for_status()
        token = await _register_or_login_live(client, aiops_config)
        headers = {"Authorization": f"Bearer {token}"}
        traces = tuple(
            [await run_live_case(case, client=client, headers=headers) for case in eligible]
        )
    return LiveSuiteRun(
        traces=traces,
        executed_case_ids=tuple(case.id for case in eligible),
        excluded_case_ids=excluded,
    )


def _live_http_timeout(config: Mapping[str, object]) -> httpx.Timeout:
    llm_config = _required_mapping(config.get("llm"))
    model_timeout = llm_config.get("timeoutSeconds")
    if not isinstance(model_timeout, (int, float)) or isinstance(model_timeout, bool):
        raise RuntimeError("Live LLM timeout must be a positive finite number.")
    timeout_seconds = float(model_timeout)
    if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise RuntimeError("Live LLM timeout must be a positive finite number.")
    return httpx.Timeout(
        connect=30.0,
        read=timeout_seconds + 30.0,
        write=30.0,
        pool=30.0,
    )


async def run_live_case(
    case: AiopsEvalCase,
    *,
    client: httpx.AsyncClient,
    headers: Mapping[str, str],
) -> AiopsEvalTrace:
    started_at = monotonic()
    created = await client.post(
        "/aiops/diagnostics",
        headers=headers,
        json={"query": case.query, "alert": case.alert},
    )
    created.raise_for_status()
    diagnostic_id = _required_api_string(_response_data(created).get("id"))
    async with client.stream(
        "POST",
        f"/aiops/diagnostics/{diagnostic_id}:stream",
        headers=headers,
    ) as stream:
        stream.raise_for_status()
        events = await _read_sse_events(stream)
    chain_response = await client.get(
        f"/aiops/diagnostics/{diagnostic_id}/evidence-chain",
        headers=headers,
    )
    chain_response.raise_for_status()
    return _live_trace_from_chain(
        case=case,
        events=events,
        chain=_response_data(chain_response),
        duration_ms=max(0.0, (monotonic() - started_at) * 1000),
    )


async def _register_or_login_live(
    client: httpx.AsyncClient,
    config: Mapping[str, object],
) -> str:
    email = _required_api_string(config.get("email"))
    password = _required_api_string(config.get("password"))
    registration = await client.post(
        "/auth/register",
        json={
            "email": email,
            "password": password,
            "displayName": _required_api_string(config.get("displayName")),
        },
    )
    response = registration
    if registration.status_code == 409:
        response = await client.post(
            "/auth/login",
            json={"email": email, "password": password},
        )
    response.raise_for_status()
    return _required_api_string(_response_data(response).get("accessToken"))


async def _read_sse_events(
    response: httpx.Response,
) -> tuple[dict[str, object], ...]:
    events: list[dict[str, object]] = []
    data_lines: list[str] = []
    async for line in response.aiter_lines():
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
            continue
        if line == "" and data_lines:
            payload = json.loads("\n".join(data_lines))
            events.append(dict(_required_mapping(payload)))
            data_lines.clear()
    if data_lines:
        payload = json.loads("\n".join(data_lines))
        events.append(dict(_required_mapping(payload)))
    return tuple(events)


def _live_trace_from_chain(
    *,
    case: AiopsEvalCase,
    events: tuple[dict[str, object], ...],
    chain: Mapping[str, object],
    duration_ms: float,
) -> AiopsEvalTrace:
    task = _required_mapping(chain.get("task"))
    owner_user_id = _required_api_string(task.get("ownerUserId"))
    planner_step = next(
        (item for item in _mapping_items(chain.get("steps")) if item.get("phase") == "planner"),
        None,
    )
    planner_payload: Mapping[str, object] = (
        _required_mapping(planner_step.get("payload")) if planner_step is not None else {}
    )
    plan = tuple(
        EvalPlanStep.model_validate(item) for item in _mapping_items(planner_payload.get("plan"))
    )
    tool_calls = tuple(
        EvalToolCall(
            id=_required_api_string(item.get("id")),
            ownerUserId=_optional_api_string(item.get("ownerUserId")) or owner_user_id,
            name=_required_api_string(item.get("toolName")),
            arguments=dict(_required_mapping(item.get("arguments"))),
            status=_required_api_string(item.get("status")),
            resultSummary=_optional_api_string(item.get("resultSummary")),
            error=_optional_api_string(item.get("errorMessage")),
        )
        for item in _mapping_items(chain.get("toolCalls"))
    )
    evidence = tuple(
        EvalEvidence(
            id=_required_api_string(item.get("id")),
            ownerUserId=_required_api_string(item.get("ownerUserId")),
            kind=_required_api_string(item.get("kind")),
            source=_required_api_string(item.get("source")),
            toolCallId=_optional_api_string(item.get("toolCallId")),
            summary=_required_api_string(item.get("summary")),
        )
        for item in _mapping_items(chain.get("evidence"))
    )
    reports = _mapping_items(chain.get("reports"))
    report_item = reports[-1] if reports else None
    report = None
    if report_item is not None:
        report_payload = _required_mapping(report_item.get("payload"))
        report = EvalReport(
            id=_required_api_string(report_item.get("id")),
            content=_required_api_string(report_item.get("content")),
            evidenceIds=tuple(_string_items(report_item.get("evidenceIds"))),
            generation=_optional_api_string(report_payload.get("reportGeneration")) or "unknown",
        )
    return AiopsEvalTrace(
        caseId=case.id,
        mode="live",
        ownerUserId=owner_user_id,
        terminalStatus=_required_api_string(task.get("status")),
        events=events,
        plan=plan,
        toolCalls=tool_calls,
        evidence=evidence,
        report=report,
        checkpoints=tuple(
            _required_api_string(item.get("checkpointNamespace"))
            for item in _mapping_items(chain.get("checkpoints"))
        ),
        durationMs=duration_ms,
    )


def _response_data(response: httpx.Response) -> Mapping[str, object]:
    payload = _required_mapping(response.json())
    return _required_mapping(payload.get("data"))


def _required_mapping(value: object) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise RuntimeError("Live API returned an invalid response.")
    return cast(Mapping[str, object], value)


def _mapping_items(value: object) -> tuple[Mapping[str, object], ...]:
    if not isinstance(value, list):
        return ()
    return tuple(_required_mapping(item) for item in cast(list[object], value))


def _string_items(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(_required_api_string(item) for item in cast(list[object], value))


def _required_api_string(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise RuntimeError("Live API returned an invalid response.")
    return value


def _optional_api_string(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


async def run_offline_case(case: AiopsEvalCase, workspace: Path) -> AiopsEvalTrace:
    """Run one case through the production diagnostic service without network I/O."""
    started_at = monotonic()
    case_workspace = workspace / case.id
    case_workspace.mkdir(parents=True, exist_ok=True)
    database_path = case_workspace / "evaluation.sqlite3"
    await asyncio.to_thread(_upgrade_database, database_path)

    engine = create_memory_engine(f"sqlite+aiosqlite:///{database_path.as_posix()}")
    try:
        repositories = create_sqlite_memory_repositories(create_memory_session_factory(engine))
        task = await repositories.diagnostics.create_task(
            owner_user_id=case.owner_user_id,
            task_id=f"evaluation_task_{uuid4().hex}",
            status="queued",
            query=case.query,
            input_payload={
                "alert": case.alert,
                "caseId": case.id,
                "mode": "offline",
            },
            created_at=EVAL_NOW,
        )
        fixture_retrieval = FixtureRetrievalTool(case)
        fixture_mcp = FixtureMcpClient(case)
        service = AiopsDiagnosticService(
            repositories=repositories,
            llm_provider=cast(LlmProvider, FixtureLlmProvider(case)),
            retrieval_tool=cast(KnowledgeRetrievalTool, fixture_retrieval),
            mcp_client=cast(LocalMcpClient, fixture_mcp),
            cls_region="fixture-region",
            cls_topic_id="fixture-topic",
        )
        events = tuple(
            [
                event
                async for event in service.stream(
                    task=task,
                    accessible_knowledge_base_ids=case.accessible_knowledge_base_ids,
                )
            ]
        )
        return await _read_trace(
            case=case,
            task_id=task.id,
            events=events,
            repositories=repositories,
            duration_ms=max(0.0, (monotonic() - started_at) * 1000),
        )
    finally:
        await engine.dispose()


async def run_offline_suite(
    suite: AiopsEvalSuite,
    cases: Sequence[AiopsEvalCase],
    output_root: Path,
) -> tuple[AiopsEvalTrace, ...]:
    """Run selected suite cases sequentially with one isolated database per case."""
    if not suite.id:
        raise ValueError("evaluation suite id is required")
    traces: list[AiopsEvalTrace] = []
    for case in cases:
        if "offline" not in case.modes:
            raise ValueError(f"evaluation case does not support offline mode: {case.id}")
        traces.append(await run_offline_case(case, workspace=output_root))
    return tuple(traces)


def canonical_trace(trace: AiopsEvalTrace) -> dict[str, object]:
    """Remove nondeterministic identifiers, clock values, and elapsed duration."""
    payload = trace.model_dump(mode="json", by_alias=True)
    payload.pop("durationMs", None)
    canonical = _canonical_value(
        payload,
        identifiers=_canonical_identifiers(trace),
    )
    return cast(dict[str, object], canonical)


async def _read_trace(
    *,
    case: AiopsEvalCase,
    task_id: str,
    events: tuple[dict[str, object], ...],
    repositories: MemoryRepositories,
    duration_ms: float,
) -> AiopsEvalTrace:
    owner_user_id = case.owner_user_id
    task = await repositories.diagnostics.get_task(
        owner_user_id=owner_user_id,
        task_id=task_id,
    )
    if task is None:
        raise RuntimeError(f"evaluation task was not persisted: {task_id}")
    steps = await repositories.diagnostics.list_steps(
        owner_user_id=owner_user_id,
        task_id=task_id,
    )
    planner_step = next((step for step in steps if step.phase == "planner"), None)
    raw_plan_value: object = planner_step.payload.get("plan") if planner_step is not None else []
    raw_plan = cast(list[object], raw_plan_value) if isinstance(raw_plan_value, list) else []
    plan = tuple(
        EvalPlanStep.model_validate(item) for item in raw_plan if isinstance(item, Mapping)
    )

    audit_repository = repositories.tool_call_audits
    audits = (
        await audit_repository.list_for_diagnostic_task(
            owner_user_id=owner_user_id,
            diagnostic_task_id=task_id,
        )
        if audit_repository is not None
        else []
    )
    tool_calls = tuple(
        EvalToolCall(
            id=audit.id,
            ownerUserId=audit.owner_user_id,
            name=audit.tool_name,
            arguments=audit.arguments,
            status=audit.status,
            resultSummary=audit.result_summary,
            error=audit.error_message,
        )
        for audit in audits
    )

    evidence_records = await repositories.diagnostics.list_evidence(
        owner_user_id=owner_user_id,
        task_id=task_id,
    )
    evidence = tuple(
        EvalEvidence(
            id=record.id,
            ownerUserId=record.owner_user_id,
            kind=record.kind,
            source=record.source,
            toolCallId=record.tool_call_id,
            summary=record.summary,
        )
        for record in evidence_records
    )

    reports = await repositories.diagnostics.list_reports(
        owner_user_id=owner_user_id,
        task_id=task_id,
    )
    links = await repositories.diagnostics.list_report_evidence_links(
        owner_user_id=owner_user_id,
        task_id=task_id,
    )
    report_record = reports[-1] if reports else None
    report = (
        EvalReport(
            id=report_record.id,
            content=report_record.content,
            evidenceIds=tuple(
                link.evidence_id for link in links if link.report_id == report_record.id
            ),
            generation=str(report_record.payload.get("reportGeneration") or "unknown"),
        )
        if report_record is not None
        else None
    )
    checkpoints = await repositories.diagnostics.list_checkpoints(
        owner_user_id=owner_user_id,
        task_id=task_id,
    )
    return AiopsEvalTrace(
        caseId=case.id,
        mode="offline",
        ownerUserId=task.owner_user_id,
        terminalStatus=task.status,
        events=events,
        plan=plan,
        toolCalls=tool_calls,
        evidence=evidence,
        report=report,
        checkpoints=tuple(checkpoint.checkpoint_ns for checkpoint in checkpoints),
        durationMs=duration_ms,
    )


def _upgrade_database(database_path: Path) -> None:
    config = Config(str(_BACKEND_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(_BACKEND_ROOT / "alembic"))
    config.set_main_option(
        "sqlalchemy.url",
        f"sqlite+aiosqlite:///{database_path.as_posix()}",
    )
    command.upgrade(config, "head")


def _fixture_report(case: AiopsEvalCase) -> str:
    service = str(case.alert.get("service") or "unknown")
    return (
        "# 告警分析报告\n\n"
        "## 📋 活跃告警清单\n\n"
        f"- 评测案例 `{case.id}`，服务 `{service}`。\n\n"
        "## 📊 结论\n\n"
        "诊断结论仅基于离线 fixture 提供的证据。"
    )


def _fixture_log_output(case: AiopsEvalCase) -> list[dict[str, object]]:
    incident_id = case.fixture.incident_id
    if incident_id is None:
        return []
    log = next(
        (
            item
            for item in generate_java_ecommerce_incident_logs(now=EVAL_NOW)
            if item["incident_id"] == incident_id
        ),
        None,
    )
    if log is None:
        return []
    return [{"text": json.dumps([{"LogJson": json.dumps(log)}])}]


def _canonical_value(
    value: object,
    *,
    identifiers: dict[str, str],
    key: str | None = None,
) -> object:
    if key in _TIMESTAMP_KEYS:
        return "<timestamp>"
    if isinstance(value, dict):
        mapping = cast(dict[str, object], value)
        return {
            item_key: _canonical_value(
                item_value,
                identifiers=identifiers,
                key=item_key,
            )
            for item_key, item_value in mapping.items()
            if item_key != "durationMs"
        }
    if isinstance(value, list):
        items = cast(list[object], value)
        return [
            _canonical_value(
                item,
                identifiers=identifiers,
                key=key,
            )
            for item in items
        ]
    if isinstance(value, str):
        return identifiers.get(value, value)
    return value


def _canonical_identifiers(trace: AiopsEvalTrace) -> dict[str, str]:
    identifiers: dict[str, str] = {}
    counters: dict[str, int] = {}
    for tool_call in trace.tool_calls:
        _remember_identifier(identifiers, counters, tool_call.id, "tool-call")
    for evidence in trace.evidence:
        _remember_identifier(identifiers, counters, evidence.id, "evidence")
    if trace.report is not None:
        _remember_identifier(identifiers, counters, trace.report.id, "report")
    for event in trace.events:
        event_id = event.get("id")
        if isinstance(event_id, str):
            _remember_identifier(identifiers, counters, event_id, "event")
        task_id = _mapping_id(event.get("task"))
        if task_id is not None:
            _remember_identifier(identifiers, counters, task_id, "task")
        result = event.get("result")
        if isinstance(result, Mapping):
            result_mapping = cast(Mapping[str, object], result)
            result_task_id = _mapping_id(result_mapping.get("task"))
            if result_task_id is not None:
                _remember_identifier(
                    identifiers,
                    counters,
                    result_task_id,
                    "task",
                )
    return identifiers


def _remember_identifier(
    identifiers: dict[str, str],
    counters: dict[str, int],
    value: str,
    label: str,
) -> None:
    if value in identifiers:
        return
    counters[label] = counters.get(label, 0) + 1
    identifiers[value] = f"<{label}-{counters[label]}>"


def _mapping_id(value: object) -> str | None:
    if not isinstance(value, Mapping):
        return None
    mapping = cast(Mapping[str, object], value)
    identifier = mapping.get("id")
    return identifier if isinstance(identifier, str) else None
