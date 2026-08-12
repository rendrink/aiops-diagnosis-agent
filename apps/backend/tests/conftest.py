from __future__ import annotations

import json
from pathlib import Path

import pytest

import super_ai.project_config as project_config


@pytest.fixture
def isolated_qwen_project_config(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    template_path = Path(__file__).resolve().parents[3] / "config" / "project.template.json"
    user_config_path = tmp_path / "default-user.project.json"
    user_config_path.write_text(
        json.dumps(
            {
                "llm": {
                    "provider": "qwen-openai",
                    "apiKey": "sk-test-not-a-secret",
                    "baseUrl": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                    "chatModel": "qwen3.7-max",
                    "embeddingModel": "text-embedding-v4",
                    "embeddingDimensions": 1024,
                    "rerankModel": "qwen3-vl-rerank",
                    "rerankUrl": (
                        "https://dashscope.aliyuncs.com/api/v1/services/rerank/"
                        "text-rerank/text-rerank"
                    ),
                    "modelCapabilities": {
                        "qwen3.7-max": {"contextWindowTokens": 1_000_000}
                    },
                    "temperature": 0.2,
                    "timeoutSeconds": 120,
                    "maxRetries": 2,
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(project_config, "DEFAULT_PROJECT_CONFIG_PATH", template_path)
    monkeypatch.setattr(project_config, "DEFAULT_USER_PROJECT_CONFIG_PATH", user_config_path)
