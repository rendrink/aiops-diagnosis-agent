import json
from pathlib import Path

from super_ai.project_config import load_project_config

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_local_project_configs_are_ignored_and_templates_are_sanitized() -> None:
    ignore_patterns = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "config/project.json" in ignore_patterns
    assert "config/user.project.json" in ignore_patterns

    base_template = json.loads(
        (REPO_ROOT / "config/project.template.json").read_text(encoding="utf-8")
    )
    user_template = json.loads(
        (REPO_ROOT / "config/user.project.template.json").read_text(encoding="utf-8")
    )

    assert base_template["llm"]["apiKey"] == ""
    assert base_template["clsMcpServer"]["secretId"] == ""
    assert base_template["clsMcpServer"]["secretKey"] == ""
    assert base_template["prometheusAlerts"]["sources"][0]["password"] == ""
    assert base_template["aiopsDemo"]["password"] == ""
    assert base_template["minio"]["accessKey"] == ""
    assert base_template["minio"]["secretKey"] == ""
    assert user_template["llm"]["apiKey"] == ""
    assert user_template["clsMcpServer"]["secretId"] == ""
    assert user_template["clsMcpServer"]["secretKey"] == ""


def test_project_templates_define_qwen_provider_without_credentials() -> None:
    base_path = REPO_ROOT / "config/project.template.json"
    user_path = REPO_ROOT / "config/user.project.template.json"
    base_config = json.loads(base_path.read_text(encoding="utf-8"))
    user_config = json.loads(user_path.read_text(encoding="utf-8"))
    merged_config = load_project_config(base_path, user_config_path=user_path)
    llm = merged_config["llm"]

    assert base_config["llm"]["apiKey"] == ""
    assert user_config["llm"]["apiKey"] == ""
    assert llm["baseUrl"] == "https://dashscope.aliyuncs.com/compatible-mode/v1"
    assert llm["chatModel"] == "qwen3.7-max"
    assert llm["embeddingModel"] == "text-embedding-v4"
    assert llm["embeddingDimensions"] == 1024
    assert llm["rerankModel"] == "qwen3-vl-rerank"
    assert llm["modelCapabilities"]["qwen3.7-max"]["contextWindowTokens"] == 1_000_000
    assert llm["maxRetries"] == 2


def test_project_template_declares_safe_prometheus_and_alertmanager_sources() -> None:
    config = json.loads(
        (REPO_ROOT / "config/project.template.json").read_text(encoding="utf-8")
    )
    sources = config["prometheusAlerts"]["sources"]

    assert sources[0]["type"] == "prometheus-v1"
    assert sources[0]["alertsApi"] == "https://prometheus.example.test/api/v1/alerts"
    assert sources[1]["type"] == "alertmanager-v2"
    assert sources[1]["alertsApi"] == "http://127.0.0.1:9093/api/v2/alerts"
