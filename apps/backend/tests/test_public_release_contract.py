import json
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]


def _json(relative_path: str) -> dict[str, Any]:
    return json.loads((REPO_ROOT / relative_path).read_text(encoding="utf-8"))


def test_npm_packages_use_public_project_scope() -> None:
    root_package = _json("package.json")
    frontend_package = _json("apps/frontend/package.json")
    contracts_package = _json("packages/api-contracts/package.json")

    assert root_package["name"] == "aiops-diagnosis-agent"
    assert frontend_package["name"] == "@aiops-diagnosis-agent/frontend"
    assert contracts_package["name"] == "@aiops-diagnosis-agent/api-contracts"
    assert (
        frontend_package["dependencies"]["@aiops-diagnosis-agent/api-contracts"]
        == "file:../../packages/api-contracts"
    )


def test_public_runtime_metadata_uses_aiops_diagnosis_agent() -> None:
    template = _json("config/project.template.json")
    pyproject = (REPO_ROOT / "apps/backend/pyproject.toml").read_text(encoding="utf-8")
    html = (REPO_ROOT / "apps/frontend/index.html").read_text(encoding="utf-8")

    assert template["app"]["projectName"] == "aiops-diagnosis-agent"
    assert template["frontend"]["title"] == "AIOps Diagnosis Agent"
    assert 'name = "aiops-diagnosis-agent-backend"' in pyproject
    assert "<title>AIOps Diagnosis Agent</title>" in html


def test_public_repository_policy_files_are_explicit() -> None:
    assert not (REPO_ROOT / "LICENSE").exists()
    for relative_path in (
        "SECURITY.md",
        "CONTRIBUTING.md",
        "THIRD_PARTY_NOTICES.md",
        ".github/workflows/ci.yml",
        ".github/dependabot.yml",
    ):
        assert (REPO_ROOT / relative_path).is_file(), relative_path

    contributing = (REPO_ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
    notices = (REPO_ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    ci_workflow = (REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "暂不接收外部代码贡献" in contributing
    assert "OpenSpec Skills" in notices
    assert "MIT" in notices
    assert (
        '      - run: npm run specs:validate\n'
        '        env:\n'
        '          OPENSPEC_TELEMETRY: "0"'
    ) in ci_workflow


def test_browser_source_uses_only_the_public_frontend_config_projection() -> None:
    browser_config = (REPO_ROOT / "apps/frontend/src/config.ts").read_text(
        encoding="utf-8"
    )
    vite_config = (REPO_ROOT / "apps/frontend/vite.config.ts").read_text(
        encoding="utf-8"
    )
    loader = REPO_ROOT / "apps/frontend/build/publicFrontendConfig.ts"

    assert "config/project.json" not in browser_config
    assert "config/user.project.json" not in browser_config
    assert loader.is_file()
    assert "loadPublicFrontendConfig" in vite_config


def test_readme_is_ready_for_a_public_github_preview() -> None:
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")

    assert readme.startswith("# AIOps Diagnosis Agent\n")
    assert "面向 OnCall 场景的多智能体故障诊断与证据评测平台" in readme
    assert "Planner" in readme
    assert "Executor" in readme
    assert "Replanner" in readme
    assert "238" in readme
    assert "93" in readme
    assert "0.9625" in readme
    assert "代码公开可见，但当前未授予一般性的使用、修改或再分发许可" in readme
    for forbidden in ("# Agent Py", "桌面与移动端", "当前真实 Live 尚未验收"):
        assert forbidden not in readme
