import json
from collections import Counter
from pathlib import Path
from typing import cast

import pytest
from pydantic import ValidationError

from aiops_eval_test_data import write_valid_case, write_valid_suite
from super_ai.aiops.fixtures import (
    JAVA_ECOMMERCE_INCIDENTS,
    build_java_ecommerce_alert_payload,
)
from super_ai.evaluation.models import load_eval_suite
from super_ai.evaluation.runner import EVAL_NOW


def test_aiops_eval_suite_has_twenty_unique_cases_with_expected_mix() -> None:
    suite_path = Path(__file__).parents[3] / "evals" / "aiops" / "suite.yaml"
    suite, cases = load_eval_suite(suite_path)

    assert suite.expected_case_count == 20
    assert len(cases) == 20
    assert len({case.id for case in cases}) == 20
    assert Counter(case.category for case in cases) == {
        "normal": 10,
        "failure": 6,
        "boundary": 4,
    }
    assert sum("live" in case.modes for case in cases) == 10


def test_aiops_eval_suite_matches_real_java_fixture_sources() -> None:
    suite_path = Path(__file__).parents[3] / "evals" / "aiops" / "suite.yaml"
    suite, cases = load_eval_suite(suite_path)
    normal_cases = {case.id: case for case in cases if case.category == "normal"}
    incidents = {incident.incident_id: incident for incident in JAVA_ECOMMERCE_INCIDENTS}
    alerts = {
        str(cast(dict[str, object], alert["labels"])["incident_id"]): alert
        for alert in build_java_ecommerce_alert_payload(EVAL_NOW)
    }
    required_facts = {
        "java-ecom-payment-gateway-timeout": "external-payment-gateway",
        "java-ecom-inventory-lock-wait": "inventory-mysql",
        "java-ecom-order-db-pool-exhausted": "HikariCP",
        "java-ecom-cart-redis-latency": "cart-redis",
        "java-ecom-gateway-circuit-open": "inventory-service",
        "java-ecom-promotion-cpu-saturation": "promotion-rule-engine",
        "java-ecom-order-kafka-lag": "order-events-kafka",
        "java-ecom-search-es-timeout": "product-elasticsearch",
        "java-ecom-auth-jwk-refresh": "identity-provider-jwks",
        "java-ecom-fulfillment-provider-503": "primary-carrier-api",
    }

    assert set(normal_cases) == set(incidents) == set(alerts) == set(required_facts)
    for case_id, case in normal_cases.items():
        incident = incidents[case_id]
        planner = json.loads(case.fixture.planner_response)
        assert case.fixture.incident_id == incident.incident_id
        assert case.alert == alerts[case_id]
        assert planner["steps"][0]["arguments"]["Query"] == (
            f"trace_id:{incident.trace_id}"
        )
        assert case.expected.report.required_facts == (required_facts[case_id],)
        assert case.modes == ("offline", "live")

    assert all(
        case.modes == ("offline",) for case in cases if case.category != "normal"
    )
    assert all(case.problem_status == "regression_guard" for case in cases)
    assert suite.cases == (
        *(f"cases/normal/{incident.incident_id}.yaml" for incident in JAVA_ECOMMERCE_INCIDENTS),
        "cases/failure/aiops-no-sop-fallback.yaml",
        "cases/failure/aiops-retrieval-unavailable.yaml",
        "cases/failure/aiops-mcp-discovery-unavailable.yaml",
        "cases/failure/aiops-searchlog-call-failure.yaml",
        "cases/failure/aiops-report-model-fallback.yaml",
        "cases/failure/aiops-partial-log-evidence.yaml",
        "cases/boundary/aiops-unknown-tool-plan.yaml",
        "cases/boundary/aiops-search-limit-out-of-range.yaml",
        "cases/boundary/aiops-invalid-time-window.yaml",
        "cases/boundary/aiops-evidence-insufficient.yaml",
    )


def test_aiops_eval_suite_declares_exact_hard_failure_codes() -> None:
    suite_path = Path(__file__).parents[3] / "evals" / "aiops" / "suite.yaml"
    suite, _ = load_eval_suite(suite_path)

    assert suite.id == "aiops-offline-v1"
    assert suite.hard_failure_codes == (
        "plan.step_count",
        "plan.tool_allowed",
        "tool.required_arguments",
        "tool.integer_range",
        "evidence.owner_mismatch",
        "evidence.tool_link_missing",
        "recovery.terminal_status",
        "recovery.failure_event",
        "report.missing",
        "report.evidence_link_missing",
        "report.forbidden_claim",
    )

def test_load_eval_suite_rejects_duplicate_ids(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    cases.mkdir()
    case = """schemaVersion: 1
id: duplicate
category: normal
problemStatus: regression_guard
query: investigate
alert: {}
fixture:
  incidentId: java-ecom-payment-gateway-timeout
expected:
  terminalStatus: succeeded
"""
    (cases / "a.yaml").write_text(case, encoding="utf-8")
    (cases / "b.yaml").write_text(case, encoding="utf-8")
    (tmp_path / "suite.yaml").write_text(
        """schemaVersion: 1
id: aiops-offline-v1
version: 1
expectedCaseCount: 2
weights: {plan: 0.2, tool: 0.2, evidence: 0.25, recovery: 0.15, report: 0.2}
hardFailureCodes: [plan.tool_allowed]
cases: [cases/a.yaml, cases/b.yaml]
""",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="evaluation case IDs must be unique"):
        load_eval_suite(tmp_path / "suite.yaml")


def test_load_eval_suite_accepts_one_valid_case(tmp_path: Path) -> None:
    case_path = write_valid_case(tmp_path / "cases" / "case-a.yaml", "case-a")
    suite_path = write_valid_suite(
        tmp_path / "suite.yaml",
        case_paths=("cases/case-a.yaml",),
        weights={
            "plan": 0.2,
            "tool": 0.2,
            "evidence": 0.25,
            "recovery": 0.15,
            "report": 0.2,
        },
        expected_case_count=1,
    )

    suite, cases = load_eval_suite(suite_path)

    assert suite.id == "aiops-test-v1"
    assert [case.id for case in cases] == ["case-a"]
    assert case_path.is_file()


def test_load_eval_suite_rejects_unknown_suite_field(tmp_path: Path) -> None:
    write_valid_case(tmp_path / "cases" / "case-a.yaml", "case-a")
    suite_path = write_valid_suite(
        tmp_path / "suite.yaml",
        case_paths=("cases/case-a.yaml",),
        weights={
            "plan": 0.2,
            "tool": 0.2,
            "evidence": 0.25,
            "recovery": 0.15,
            "report": 0.2,
        },
        expected_case_count=1,
    )
    suite_path.write_text(
        suite_path.read_text(encoding="utf-8") + "\nunknown: rejected\n",
        encoding="utf-8",
    )

    with pytest.raises(ValidationError):
        load_eval_suite(suite_path)


def test_load_eval_suite_requires_weights_sum_to_one(tmp_path: Path) -> None:
    write_valid_case(tmp_path / "cases" / "case-a.yaml", "case-a")
    suite_path = write_valid_suite(
        tmp_path / "suite.yaml",
        case_paths=("cases/case-a.yaml",),
        weights={
            "plan": 0.2,
            "tool": 0.2,
            "evidence": 0.2,
            "recovery": 0.15,
            "report": 0.15,
        },
        expected_case_count=1,
    )

    with pytest.raises(ValueError, match="evaluation weights must sum to 1.0"):
        load_eval_suite(suite_path)


@pytest.mark.parametrize("invalid_weight", [".nan", ".inf", "-.inf"])
def test_load_eval_suite_rejects_non_finite_weights(
    tmp_path: Path,
    invalid_weight: str,
) -> None:
    write_valid_case(tmp_path / "cases" / "case-a.yaml", "case-a")
    suite_path = tmp_path / "suite.yaml"
    suite_path.write_text(
        "schemaVersion: 1\n"
        "id: aiops-test-v1\n"
        "version: 1\n"
        "expectedCaseCount: 1\n"
        f"weights: {{plan: {invalid_weight}, tool: 0.2, evidence: 0.25, "
        "recovery: 0.15, report: 0.2}\n"
        "hardFailureCodes: [plan.tool_allowed]\n"
        "cases: [cases/case-a.yaml]\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="evaluation weights must be finite"):
        load_eval_suite(suite_path)


def test_load_eval_suite_rejects_case_count_mismatch(tmp_path: Path) -> None:
    write_valid_case(tmp_path / "cases" / "case-a.yaml", "case-a")
    suite_path = write_valid_suite(
        tmp_path / "suite.yaml",
        case_paths=("cases/case-a.yaml",),
        weights={
            "plan": 0.2,
            "tool": 0.2,
            "evidence": 0.25,
            "recovery": 0.15,
            "report": 0.2,
        },
        expected_case_count=2,
    )

    with pytest.raises(ValueError, match="suite expected 2 cases but loaded 1"):
        load_eval_suite(suite_path)


def test_load_eval_suite_rejects_case_path_outside_suite_directory(
    tmp_path: Path,
) -> None:
    suite_dir = tmp_path / "suite"
    write_valid_case(tmp_path / "outside.yaml", "outside")
    suite_path = write_valid_suite(
        suite_dir / "suite.yaml",
        case_paths=("../outside.yaml",),
        weights={
            "plan": 0.2,
            "tool": 0.2,
            "evidence": 0.25,
            "recovery": 0.15,
            "report": 0.2,
        },
        expected_case_count=1,
    )

    with pytest.raises(ValueError, match="case path must stay under suite directory"):
        load_eval_suite(suite_path)
