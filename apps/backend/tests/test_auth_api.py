from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import cast

import httpx
import pytest
from alembic import command
from alembic.config import Config

from super_ai.api.app import AiopsDiagnosticRunner, create_app
from super_ai.memory.repositories import (
    BackgroundJobRecord,
    BackgroundJobRepository,
    DiagnosticTaskRecord,
    MemoryRepositories,
)

pytestmark = pytest.mark.usefixtures("isolated_qwen_project_config")


class _ImmediateAiopsRunner:
    async def stream(
        self,
        *,
        task: DiagnosticTaskRecord,
        accessible_knowledge_base_ids: Sequence[str],
    ) -> AsyncIterator[dict[str, object]]:
        del accessible_knowledge_base_ids
        yield {
            "id": "evt_auth_scope",
            "type": "task.status",
            "channel": "aiops",
            "timestamp": "2026-07-10T00:00:00+00:00",
            "task": {
                "id": task.id,
                "status": "running",
                "message": "Running test diagnostic",
                "progress": 10,
            },
        }


@pytest.mark.asyncio
async def test_register_login_me_logout_and_revoked_token_flow(
    migrated_database_url: str,
) -> None:
    transport = httpx.ASGITransport(app=create_app(database_url=migrated_database_url))
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        register_response = await client.post(
            "/auth/register",
            json={
                "email": "timi@example.com",
                "displayName": "Timi",
                "password": "correct horse battery staple",
            },
        )
        register_payload = register_response.json()
        token = register_payload["data"]["accessToken"]

        assert register_response.status_code == 201
        assert register_payload["ok"] is True
        assert register_payload["data"]["user"]["email"] == "timi@example.com"
        assert "password" not in str(register_payload).lower()

        me_response = await client.get("/auth/me", headers=_auth_headers(token))
        assert me_response.status_code == 200
        assert me_response.json()["data"]["email"] == "timi@example.com"

        logout_response = await client.post("/auth/logout", headers=_auth_headers(token))
        assert logout_response.status_code == 200

        revoked_response = await client.get("/auth/me", headers=_auth_headers(token))
        assert revoked_response.status_code == 401
        assert revoked_response.json()["error"]["code"] == "AUTH_SESSION_REVOKED"

        login_response = await client.post(
            "/auth/login",
            json={"email": "timi@example.com", "password": "correct horse battery staple"},
        )
        assert login_response.status_code == 200
        assert login_response.json()["data"]["accessToken"] != token


@pytest.mark.asyncio
async def test_auth_errors_use_unified_response_shape(migrated_database_url: str) -> None:
    transport = httpx.ASGITransport(app=create_app(database_url=migrated_database_url))
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        invalid_login = await client.post(
            "/auth/login",
            json={"email": "missing@example.com", "password": "wrong password"},
        )
        anonymous_me = await client.get("/auth/me")

        assert invalid_login.status_code == 401
        assert invalid_login.json()["ok"] is False
        assert invalid_login.json()["error"]["code"] == "AUTH_INVALID_CREDENTIALS"
        assert invalid_login.json()["meta"]["requestId"]
        assert anonymous_me.status_code == 401
        assert anonymous_me.json()["error"]["code"] == "AUTH_UNAUTHENTICATED"


@pytest.mark.asyncio
async def test_local_frontend_cors_preflight_is_allowed(migrated_database_url: str) -> None:
    transport = httpx.ASGITransport(app=create_app(database_url=migrated_database_url))
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.options(
            "/auth/register",
            headers={
                "Origin": "http://127.0.0.1:5173",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
            },
        )

        assert response.status_code == 200
        assert response.headers["access-control-allow-origin"] == "http://127.0.0.1:5173"


@pytest.mark.asyncio
async def test_protected_resources_require_authentication(migrated_database_url: str) -> None:
    transport = httpx.ASGITransport(app=create_app(database_url=migrated_database_url))
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        protected_requests = [
            await client.get("/knowledge-bases"),
            await client.post("/chat/sessions", json={"title": "incident"}),
            await client.post("/aiops/diagnostics", json={"query": "latency"}),
        ]
        assert all(response.status_code == 401 for response in protected_requests)
        assert all(
            response.json()["error"]["code"] == "AUTH_UNAUTHENTICATED"
            for response in protected_requests
        )

        token = (
            await client.post(
                "/auth/register",
                json={
                    "email": "timi@example.com",
                    "displayName": "Timi",
                    "password": "correct horse battery staple",
                },
            )
        ).json()["data"]["accessToken"]

        knowledge_base_response = await client.get("/knowledge-bases", headers=_auth_headers(token))
        assert knowledge_base_response.status_code == 200
        assert (
            await client.post(
                "/chat/sessions",
                json={"title": "incident"},
                headers=_auth_headers(token),
            )
        ).status_code == 201
        assert (
            await client.post(
                "/aiops/diagnostics",
                json={"query": "latency"},
                headers=_auth_headers(token),
            )
        ).status_code == 202


@pytest.mark.asyncio
async def test_protected_resources_are_scoped_to_current_user(
    migrated_database_url: str,
) -> None:
    app = create_app(
        database_url=migrated_database_url,
        aiops_diagnostic_runner=cast(AiopsDiagnosticRunner, _ImmediateAiopsRunner()),
    )
    transport = httpx.ASGITransport(app=app)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://testserver",
        ) as client:
            user_a = (
                await client.post(
                    "/auth/register",
                    json={
                        "email": "a@example.com",
                        "displayName": "User A",
                        "password": "correct horse battery staple",
                    },
                )
            ).json()["data"]
            user_b = (
                await client.post(
                    "/auth/register",
                    json={
                        "email": "b@example.com",
                        "displayName": "User B",
                        "password": "correct horse battery staple",
                    },
                )
            ).json()["data"]

            chat_response = await client.post(
                "/chat/sessions",
                json={"title": "User A incident"},
                headers=_auth_headers(user_a["accessToken"]),
            )
            diagnostic_response = await client.post(
                "/aiops/diagnostics",
                json={"query": "latency for user A"},
                headers=_auth_headers(user_a["accessToken"]),
            )

            assert chat_response.status_code == 201
            assert chat_response.json()["data"]["ownerUserId"] == user_a["user"]["id"]
            assert diagnostic_response.status_code == 202
            diagnostic_payload = diagnostic_response.json()["data"]
            assert diagnostic_payload["ownerUserId"] == user_a["user"]["id"]
            background_job_id = diagnostic_payload["backgroundJob"]["id"]
            repositories = cast(MemoryRepositories, app.state.memory_repositories)
            background_jobs = repositories.background_jobs
            assert background_jobs is not None
            background_job = await _wait_for_background_job_terminal(
                background_jobs,
                owner_user_id=user_a["user"]["id"],
                job_id=background_job_id,
            )
            assert background_job.status == "succeeded"

            kb_response = await client.get(
                "/knowledge-bases",
                headers=_auth_headers(user_b["accessToken"]),
            )

            assert kb_response.status_code == 200
            knowledge_base_items = kb_response.json()["data"]["items"]
            assert all(
                item["ownerUserId"] == user_b["user"]["id"]
                for item in knowledge_base_items
            )

            user_b_chat_read = await client.get(
                f"/chat/sessions/{chat_response.json()['data']['id']}",
                headers=_auth_headers(user_b["accessToken"]),
            )
            user_b_diagnostic_read = await client.get(
                f"/aiops/diagnostics/{diagnostic_payload['id']}",
                headers=_auth_headers(user_b["accessToken"]),
            )

            assert user_b_chat_read.status_code == 403
            assert user_b_chat_read.json()["error"]["code"] == "AUTH_FORBIDDEN"
            assert user_b_diagnostic_read.status_code == 403
            assert user_b_diagnostic_read.json()["error"]["code"] == "AUTH_FORBIDDEN"


async def _wait_for_background_job_terminal(
    repository: BackgroundJobRepository,
    *,
    owner_user_id: str,
    job_id: str,
    timeout_seconds: float = 5.0,
) -> BackgroundJobRecord:
    terminal_statuses = {"succeeded", "failed", "cancelled"}
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_seconds
    last_status = "missing"
    while loop.time() < deadline:
        job = await repository.get(owner_user_id=owner_user_id, job_id=job_id)
        if job is not None:
            last_status = job.status
            if job.status in terminal_statuses:
                return job
        await asyncio.sleep(0.01)
    raise AssertionError(
        f"Timed out waiting for background job {job_id} to reach a terminal status "
        f"after {timeout_seconds:.1f}s; last status: {last_status}."
    )


def _auth_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def migrated_database_url(tmp_path: Path) -> str:
    database_path = tmp_path / "auth-api.sqlite3"
    config = Config("alembic.ini")
    config.set_main_option("script_location", "alembic")
    config.set_main_option("sqlalchemy.url", f"sqlite+aiosqlite:///{database_path}")
    command.upgrade(config, "head")
    return f"sqlite+aiosqlite:///{database_path}"
