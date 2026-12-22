import json
import shutil
import sys
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from snapvault.__main__ import main
from snapvault.processor import process

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / "spec" / "capture.schema.json").read_text())


@pytest.fixture
def repo(tmp_path):
    shutil.copytree(ROOT / "templates", tmp_path / "templates")
    return tmp_path


def run(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["snapvault", *args])
    return main()


def manifest_of(folder):
    return json.loads((folder / "capture.json").read_text())


def test_new_text_creates_ready_capture_then_process_makes_note(repo, monkeypatch, capsys):
    assert run(monkeypatch, "new", "--text", "Hello CLI", "--title", "Why",
               "--repo-root", str(repo)) == 0
    folder = Path(capsys.readouterr().out.strip())
    assert folder.parent == repo / "inbox"
    assert (folder / "READY").stat().st_size == 0
    manifest = manifest_of(folder)
    Draft202012Validator(SCHEMA).validate(manifest)
    assert manifest["kind"] == "text" and manifest["note"] == "Why"
    assert run(monkeypatch, "process", "--repo-root", str(repo)) == 0
    out = capsys.readouterr().out
    notes = list((repo / "notes").glob("*.md"))
    assert len(notes) == 1 and f"-> notes/{notes[0].name}" in out
    assert not folder.exists()


def test_new_url_matches_schema(repo, monkeypatch, capsys):
    assert run(monkeypatch, "new", "--url", "https://example.com/a",
               "--repo-root", str(repo)) == 0
    folder = Path(capsys.readouterr().out.strip())
    manifest = manifest_of(folder)
    Draft202012Validator(SCHEMA).validate(manifest)
    assert manifest["kind"] == "url" and manifest["url"] == "https://example.com/a"
    assert folder.name == manifest["created_at"].translate(
        {ord("-"): None, ord(":"): None}) + "-" + manifest["id"]


def test_new_rejects_invalid_url_and_leaves_no_folder(repo, monkeypatch, capsys):
    assert run(monkeypatch, "new", "--url", "ftp://example.com", "--repo-root", str(repo)) == 1
    assert "Could not create capture" in capsys.readouterr().out
    assert list((repo / "inbox").iterdir()) == []


def test_new_requires_exactly_one_source(repo, monkeypatch):
    with pytest.raises(SystemExit):
        run(monkeypatch, "new", "--repo-root", str(repo))
    with pytest.raises(SystemExit):
        run(monkeypatch, "new", "--url", "https://a.example", "--text", "x",
            "--repo-root", str(repo))


@pytest.mark.parametrize("config,message", [
    ("after_process: keep\n", "Invalid after_process"),
    ("notes_dir: 5\n", "Path must be a relative path"),
    ("notes_dir: [\n", "while parsing a flow node"),
    ("- a list\n", "snapvault.yml must contain a mapping"),
    ("template: missing.md\n", "missing.md"),
])
@pytest.mark.parametrize("args", [("process",), ("publish", "main")])
def test_configuration_errors_are_one_line(repo, monkeypatch, capsys, args, config, message):
    (repo / "snapvault.yml").write_text(config)
    monkeypatch.chdir(repo)
    assert run(monkeypatch, *args) == 1
    line, = capsys.readouterr().out.splitlines()
    assert line.startswith("Could not process captures: ") and message in line


def test_unknown_setting_is_reported(repo, monkeypatch, capsys):
    (repo / "snapvault.yml").write_text("after_proces: move\ncolour: red\n")
    assert run(monkeypatch, "process", "--repo-root", str(repo)) == 0
    out = capsys.readouterr().out.splitlines()
    assert ("::warning::Unknown setting in snapvault.yml: after_proces "
            "(did you mean after_process?)") in out
    assert "::warning::Unknown setting in snapvault.yml: colour" in out


def test_process_reports_empty_inbox(repo, capsys):
    assert process(repo) == 0
    assert "Nothing to process" in capsys.readouterr().out
    (repo / "inbox").mkdir()
    (repo / "inbox" / "20260101T000000Z-a1b2c3d4").mkdir()
    assert process(repo) == 0
    assert "Nothing to process" in capsys.readouterr().out


@pytest.mark.parametrize("args", [("new", "--text", "hello"), ("process",)])
def test_missing_repo_root_is_reported_without_creation(repo, monkeypatch, capsys, args):
    missing = repo / "missing"
    assert run(monkeypatch, *args, "--repo-root", str(missing)) == 1
    assert "repo-root" in capsys.readouterr().out
    assert not missing.exists()
