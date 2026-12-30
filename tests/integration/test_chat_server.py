"""The backend that a public tunnel would reach: the chat routes and nothing else."""

import plistlib
import subprocess
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from curie_audit_plane import cli
from curie_audit_plane.api.chat_app import MAX_BODY_BYTES, create_chat_app
from curie_audit_plane.config import settings
from tests.integration.test_chat import Env, Model, finish

TOKEN = "t" * 64
GOOD = {"Authorization": f"Bearer {TOKEN}"}
ASK = {"patient_id": "elena-marsh", "kind": "question", "question": "Is she getting worse?"}
INSTALL = Path(__file__).resolve().parents[2] / "deploy/mac-mini/install.sh"


@pytest.fixture
def env(tmp_path):
    made = Env(tmp_path, Model())
    made.app = create_chat_app(made.chat, TOKEN)
    yield made
    made.chat.close()


def test_a_question_works_from_start_to_audit(env):
    client = TestClient(env.app, headers=GOOD)
    turn = finish(client, client.post("/chat/turns", json=ASK).json()["id"])
    assert turn["state"] == "DONE"
    assert client.get(f"/chat/turns/{turn['id']}/audit").json()["verification"]["status"] == "VERIFIED"


@pytest.mark.parametrize("path", ["/transactions", "/content/sha256/" + "a" * 64, "/encounters", "/", "/docs", "/openapi.json", "/assets/x"])
def test_nothing_but_the_chat_exists(env, path):
    assert TestClient(env.app, headers=GOOD).get(path).status_code == 404


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}, {"Authorization": TOKEN}, {"Authorization": "Bearer "}])
@pytest.mark.parametrize("path", ["/chat/status", "/", "/transactions"])
def test_strangers_get_the_same_answer_everywhere_and_leave_no_record(env, headers, path):
    refused = TestClient(env.app).get(path, headers=headers)
    assert refused.status_code == 401 and refused.json() == {"detail": "not allowed"}
    assert env.pipeline.services.audit.streams() == {}


def test_large_or_unmeasured_bodies_are_refused_before_they_are_read(env):
    client = TestClient(env.app, headers=GOOD)
    assert client.post("/chat/turns", content=b"x" * (MAX_BODY_BYTES + 1)).status_code == 413
    assert client.post("/chat/turns", content=iter([b"{}"])).status_code == 411
    longest = {**ASK, "question": "\U0001f600" * 500}
    assert client.post("/chat/turns", json=longest).status_code == 202


def test_clearing_cookies_does_not_reset_the_limit_for_a_network(env):
    env.chat.limits = replace(env.chat.limits, per_network=3, max_waiting=50)
    here, there = {**GOOD, "X-Visitor-Network": "a" * 64}, {**GOOD, "X-Visitor-Network": "b" * 64}

    def ask_as_new_visitor(headers):
        return TestClient(env.app, headers=headers).post("/chat/turns", json=ASK)

    assert [ask_as_new_visitor(here).status_code for _ in range(4)] == [202, 202, 202, 429]
    detail = ask_as_new_visitor(here).json()["detail"]
    assert detail["code"] == "limit_reached" and detail["retry_at"] and "network" in detail["message"]
    assert ask_as_new_visitor(there).status_code == 202
    env.now += timedelta(hours=1, minutes=1)
    assert ask_as_new_visitor(here).status_code == 202


def test_a_network_is_never_written_down(env, tmp_path):
    client = TestClient(env.app, headers={**GOOD, "X-Visitor-Network": "c" * 64})
    finish(client, client.post("/chat/turns", json=ASK).json()["id"])
    env.chat.close()
    assert all(b"c" * 64 not in path.read_bytes() for path in tmp_path.rglob("*") if path.is_file())


@pytest.mark.parametrize("token", ["", "short"])
def test_it_will_not_start_with_a_weak_token(env, token):
    with pytest.raises(ValueError, match="CAP_CHAT_TOKEN"):
        create_chat_app(env.chat, token)


def test_the_command_listens_on_this_computer_only(tmp_path, monkeypatch):
    import uvicorn

    started = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **options: started.update(options))
    for name, value in {
        "data_dir": tmp_path, "signing_key_path": tmp_path / "k", "verifying_key_path": tmp_path / "p", "chat_token": TOKEN,
    }.items():
        monkeypatch.setattr(settings, name, value)
    assert cli.main(["serve-chat", "--port", "8096"]) == 0
    assert started["host"] == "127.0.0.1" and started["port"] == 8096 and started["access_log"] is False
    with pytest.raises(SystemExit):
        cli.main(["serve-chat", "--host", "0.0.0.0"])
    monkeypatch.setattr(settings, "chat_token", "")
    with pytest.raises(SystemExit, match="CAP_CHAT_TOKEN"):
        cli.main(["serve-chat"])


def test_the_mac_mini_service_starts_itself_and_holds_no_secret(tmp_path):
    folder = tmp_path / "a & b"
    folder.mkdir()
    shown = subprocess.run(["bash", str(INSTALL), "show", str(folder)], capture_output=True, check=True)
    service = plistlib.loads(shown.stdout)
    assert service["RunAtLoad"] is True and service["KeepAlive"] is True
    assert service["ProgramArguments"][1:] == ["serve-chat", "--port", "8096"]
    assert service["WorkingDirectory"] == str(folder)
    assert "EnvironmentVariables" not in service
    shown = subprocess.run(["bash", str(INSTALL), "show-tunnel", str(folder)], capture_output=True, check=True)
    tunnel = plistlib.loads(shown.stdout)
    assert tunnel["ProgramArguments"][1:3] == ["http", "127.0.0.1:8096"]
    assert "--inspect=false" in tunnel["ProgramArguments"]
    assert tunnel["StandardOutPath"] == f"{folder}/tunnel.log" != service["StandardOutPath"]
