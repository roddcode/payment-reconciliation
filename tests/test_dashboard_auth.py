"""Dashboard bind-host authentication and demo token tests (T4, S0/S4)."""

from __future__ import annotations

import logging
import os
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from typer.testing import CliRunner

import payment_reconciliation.api.app as app_module
from payment_reconciliation.api import WEBHOOK_TOKEN_ENV, create_app
from payment_reconciliation.cli import app as cli_app
from payment_reconciliation.storage import Database

TOKEN = "synthetic-dashboard-token-t4-not-real"
WRONG = "synthetic-wrong-token-t4-not-real"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
PROTECTED = ("/", "/api/summary", "/api/outcomes")
RUNNER = CliRunner()


@pytest.fixture()
def protected_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    monkeypatch.setenv(WEBHOOK_TOKEN_ENV, TOKEN)
    return create_app(Database(tmp_path / "auth.sqlite3"), require_dashboard_auth=True)


@pytest.mark.parametrize("path", PROTECTED)
@pytest.mark.parametrize(
    ("headers", "status"),
    [
        ({}, 401),
        ({"Authorization": f"Bearer {WRONG}"}, 401),
        ({"Authorization": f"Basic {TOKEN}"}, 401),
        (AUTH, 200),
    ],
)
def test_dashboard_routes_require_matching_bearer(
    protected_app: FastAPI, path: str, headers: dict[str, str], status: int
) -> None:
    with TestClient(protected_app) as client:
        response = client.get(path, headers=headers)
    assert response.status_code == status
    if status == 401:
        assert response.content == b""


def test_auth_precedes_database_reads_and_ignores_spoofed_headers(
    protected_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _fail(*args: object, **kwargs: object) -> None:
        raise AssertionError("database read attempted")

    monkeypatch.setattr(app_module, "build_dashboard_snapshot", _fail)
    spoofed = {
        "Host": "localhost",
        "X-Forwarded-For": "127.0.0.1",
        "X-Forwarded-Host": "localhost",
        "X-Real-IP": "127.0.0.1",
    }
    bad = {"Authorization": f"Bearer {WRONG}"}
    with TestClient(protected_app) as client:
        for path in PROTECTED:
            assert client.get(path).status_code == 401
            assert client.get(path, headers=bad).status_code == 401
            assert client.get(path, headers=spoofed).status_code == 401
        health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("127.0.0.1", True), ("127.0.0.2", True), ("::1", True), ("localhost", True),
        ("0.0.0.0", False), ("::", False), ("192.168.1.10", False),
        ("example.com", False), ("", False),
    ],
)
def test_is_loopback_host(host: str, expected: bool) -> None:
    assert app_module.is_loopback_host(host) is expected


def test_demo_off_loopback_refusal_and_no_serve_token_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(WEBHOOK_TOKEN_ENV, raising=False)
    db_path = tmp_path / "never-created.sqlite3"

    def _fail_run(*args: object, **kwargs: object) -> None:
        raise AssertionError("uvicorn.run must not be called")

    monkeypatch.setattr("payment_reconciliation.cli.uvicorn.run", _fail_run)
    result = RUNNER.invoke(cli_app, ["demo", "--db", str(db_path), "--host", "0.0.0.0"])
    assert result.exit_code == 2
    assert result.stdout == (
        f"Refusing to serve demo off loopback: {WEBHOOK_TOKEN_ENV} must be set and non-empty.\n"
    )
    assert result.stderr == ""
    assert not db_path.exists()

    no_serve_db = tmp_path / "no-serve.sqlite3"
    ok = RUNNER.invoke(
        cli_app,
        ["demo", "--db", str(no_serve_db), "--host", "0.0.0.0", "--no-serve"],
    )
    assert ok.exit_code == 0, ok.output
    assert ok.stderr == ""
    assert no_serve_db.exists()


def test_loopback_demo_generates_fresh_unprinted_tokens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.delenv(WEBHOOK_TOKEN_ENV, raising=False)
    caplog.set_level(logging.DEBUG)
    tokens: list[str] = []
    outputs: list[str] = []

    def _capture_run(app: FastAPI, **kwargs: object) -> None:
        tokens.append(os.environ[WEBHOOK_TOKEN_ENV])

    monkeypatch.setattr("payment_reconciliation.cli.uvicorn.run", _capture_run)
    for index in range(2):
        result = RUNNER.invoke(cli_app, ["demo", "--db", str(tmp_path / f"loop-{index}.sqlite3")])
        assert result.exit_code == 0, result.output
        assert result.stderr == ""
        outputs.append(result.output)
    assert len(set(tokens)) == 2
    assert all(len(token) >= 32 for token in tokens)
    assert all(token not in output for token in tokens for output in outputs)
    assert all(token not in record.getMessage() for token in tokens for record in caplog.records)
    assert WEBHOOK_TOKEN_ENV not in os.environ


def test_off_loopback_demo_with_env_token_enables_dashboard_auth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(WEBHOOK_TOKEN_ENV, TOKEN)
    apps: list[FastAPI] = []

    def _capture_run(app: FastAPI, **kwargs: object) -> None:
        apps.append(app)

    monkeypatch.setattr("payment_reconciliation.cli.uvicorn.run", _capture_run)
    result = RUNNER.invoke(
        cli_app, ["demo", "--db", str(tmp_path / "remote.sqlite3"), "--host", "0.0.0.0"]
    )
    assert result.exit_code == 0, result.output
    assert TOKEN not in result.output
    with TestClient(apps[0]) as client:
        assert client.get("/").status_code == 401
        assert client.get("/", headers=AUTH).status_code == 200


@pytest.mark.parametrize(
    ("host", "expected"),
    [("127.0.0.1", 200), ("localhost", 200), ("0.0.0.0", 401), ("192.168.1.10", 401)],
)
def test_serve_sets_dashboard_auth_from_bind_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host: str, expected: int
) -> None:
    monkeypatch.setenv(WEBHOOK_TOKEN_ENV, TOKEN)
    apps: list[FastAPI] = []

    def _capture_run(app: FastAPI, **kwargs: object) -> None:
        apps.append(app)

    monkeypatch.setattr("payment_reconciliation.cli.uvicorn.run", _capture_run)
    result = RUNNER.invoke(
        cli_app, ["serve", "--db", str(tmp_path / f"serve-{host}.sqlite3"), "--host", host]
    )
    assert result.exit_code == 0, result.output
    with TestClient(apps[0]) as client:
        for path in PROTECTED:
            assert client.get(path).status_code == expected
            assert client.get(path, headers=AUTH).status_code == 200
