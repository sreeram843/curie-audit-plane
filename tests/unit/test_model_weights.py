import hashlib
import json
import subprocess
import sys

import pytest

from curie_audit_plane import cli, weights_hash
from curie_audit_plane.adapters.model_details import add_weights
from curie_audit_plane.config import settings

SHA = hashlib.sha256(b"weights").hexdigest()


@pytest.fixture
def folder(tmp_path):
    root = tmp_path / "model"
    (root / "sub").mkdir(parents=True)
    (root / "model.safetensors").write_bytes(b"weights")
    (root / "config.json").write_text("{}")
    (root / "sub" / "a.txt").write_text("x")
    (root / ".DS_Store").write_text("junk")
    return root


def test_every_file_counts_towards_the_fingerprint(folder):
    first = weights_hash.fingerprint(folder)
    assert first["weights"] == [{"name": "model.safetensors", "sha256": SHA}]
    assert first["file_count"] == 3 and first["size_bytes"] == 10
    lines = [
        f"{hashlib.sha256(b'{}').hexdigest()}  config.json\n", f"{SHA}  model.safetensors\n",
        f"{hashlib.sha256(b'x').hexdigest()}  sub/a.txt\n",
    ]
    assert first["files_sha256"] == hashlib.sha256("".join(lines).encode()).hexdigest()
    (folder / "config.json").write_text("[]")
    second = weights_hash.fingerprint(folder)
    assert second["files_sha256"] != first["files_sha256"] and second["weights"] == first["weights"]


def test_a_folder_without_weights_is_refused(tmp_path):
    with pytest.raises(ValueError, match="no weights"):
        weights_hash.fingerprint(tmp_path)


def test_the_script_runs_alone_as_it_does_over_ssh(folder):
    source = open(weights_hash.__file__).read()
    done = subprocess.run([sys.executable, "-I", "-", str(folder)], input=source, capture_output=True, text=True, check=True)
    assert json.loads(done.stdout)["files_sha256"] == weights_hash.fingerprint(folder)["files_sha256"]


def _saved(tmp_path, **changes):
    entry = {
        "files_sha256": "a" * 64, "weights": [{"name": "model.safetensors", "sha256": SHA}],
        "file_count": 3, "size_bytes": 10, "measured_at": "2026-12-29T21:00:00+00:00", **changes,
    }
    path = tmp_path / "model-weights.json"
    path.write_text(json.dumps({"medgemma": entry}))
    return path


DETAILS = {"name": "Medgemma", "size_bytes": 10, "not_provided": ["weights_sha256"]}


def test_a_matching_fingerprint_is_added(tmp_path):
    details = add_weights(DETAILS, "medgemma", _saved(tmp_path))
    assert details["weights"]["files_sha256"] == "a" * 64 and details["weights"]["weights"][0]["sha256"] == SHA
    assert details["not_provided"] == [] and DETAILS["not_provided"] == ["weights_sha256"]


@pytest.mark.parametrize("size", [11, None])
def test_a_fingerprint_that_may_be_out_of_date_is_not_shown_as_current(tmp_path, size):
    details = add_weights({**DETAILS, "size_bytes": size}, "medgemma", _saved(tmp_path))
    assert details["weights"] == {"out_of_date": True, "measured_at": "2026-12-29T21:00:00+00:00"}
    assert details["not_provided"] == ["weights_sha256"]


def test_no_fingerprint_or_a_broken_one_changes_nothing(tmp_path):
    assert add_weights(DETAILS, "medgemma", tmp_path / "missing.json") == DETAILS
    assert add_weights(DETAILS, "other", _saved(tmp_path)) == DETAILS
    assert add_weights(DETAILS, "medgemma", _saved(tmp_path, files_sha256="nope")) == DETAILS
    (tmp_path / "model-weights.json").write_text("not json")
    assert add_weights(DETAILS, "medgemma", tmp_path / "model-weights.json") == DETAILS


def test_the_command_saves_a_fingerprint_and_keeps_the_others(tmp_path, folder, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    path = _saved(tmp_path)
    assert cli.main(["fingerprint-model", "new-model", str(folder)]) == 0
    saved = json.loads(path.read_text())
    assert set(saved) == {"medgemma", "new-model"} and saved["new-model"]["weights"][0]["sha256"] == SHA


def test_a_remote_folder_is_read_over_ssh_without_shell_tricks(tmp_path, folder, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    calls = []

    def run(command, **options):
        calls.append((command, options))
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps(weights_hash.fingerprint(folder)))

    monkeypatch.setattr(subprocess, "run", run)
    assert cli.main(["fingerprint-model", "m", "/models/a b; rm x", "--host", "mini"]) == 0
    command, options = calls[0]
    assert command[0] == "ssh" and command[-2] == "mini" and command[-1] == "python3 -I - '/models/a b; rm x'"
    assert "def fingerprint" in options["input"]
    with pytest.raises(SystemExit):
        cli.main(["fingerprint-model", "m", "/x", "--host=-oProxyCommand=x"])
