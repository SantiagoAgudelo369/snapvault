import hashlib
import json
import re
import shutil
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator

from snapvault import processor
from snapvault.processor import load_config, process, valid_name, validate

ROOT = Path(__file__).resolve().parents[1]
DATA = b"image bytes"


@pytest.fixture
def repo(tmp_path):
    shutil.copytree(ROOT / "templates", tmp_path / "templates")
    return tmp_path


@pytest.fixture
def outside(tmp_path_factory):
    return tmp_path_factory.mktemp("outside")


def capture(repo, ready=True, attachment=False, timestamp="20260101T123000Z",
            ident="a1b2c3d4", names=("image.png",), extra=None, remove=()):
    created = f"{timestamp[:4]}-{timestamp[4:6]}-{timestamp[6:8]}T" \
              f"{timestamp[9:11]}:{timestamp[11:13]}:{timestamp[13:15]}Z"
    folder = repo / "inbox" / f"{timestamp}-{ident}"
    folder.mkdir(parents=True)
    manifest = {
        "schema_version": 1,
        "id": ident,
        "created_at": created,
        "client": {"name": "Test", "version": "1", "platform": "android"},
        "kind": "text",
        "text": "Hello: world",
        "note": "Remember this",
        "files": [],
    }
    if attachment:
        manifest["kind"] = "file"
        for name in names:
            try:
                (folder / name).write_bytes(DATA)
            except (OSError, ValueError):
                pass  # names that cannot exist on disk are part of the test
            manifest["files"].append({
                "name": name, "mime": "image/png", "size": len(DATA),
                "sha256": hashlib.sha256(DATA).hexdigest(),
            })
    manifest.update(extra or {})
    for key in remove:
        del manifest[key]
    (folder / "capture.json").write_text(json.dumps(manifest))
    if ready:
        (folder / "READY").touch()
    return folder


def error_text(folder):
    return (folder / "ERROR.md").read_text()


def body_of(note):
    return note.split("---", 2)[2]


def test_ready_dry_run_idempotency(repo):
    folder = capture(repo, ready=False)
    assert process(repo) == 0
    assert not (repo / "notes").exists()
    (folder / "READY").touch()
    assert process(repo, dry_run=True) == 0
    assert folder.exists()
    assert not (repo / "notes").exists()
    assert process(repo) == 0
    target = repo / "notes/2026-01-01-hello-world.md"
    original = target.read_text()
    assert not folder.exists()
    assert "Hello: world" in original
    capture(repo)
    assert process(repo) == 0
    assert target.read_text() == original
    assert not folder.exists()


def test_size_error_and_retry(repo):
    folder = capture(repo, attachment=True)
    config = repo / "snapvault.yml"
    config.write_text("max_file_mb: 0.000001\n")
    assert process(repo) == 1
    assert "size limit" in error_text(folder)
    assert not (repo / "notes").exists()
    config.write_text("after_process: move\n")
    assert process(repo) == 0
    assert (repo / "processed" / folder.name / "READY").exists()
    assert (repo / "notes/attachments/a1b2c3d4/image.png").read_bytes() == DATA


def test_empty_template_fields_leave_no_blank_lines(repo):
    capture(repo, extra={"text": "First\n\n\n\nSecond"}, remove=("note",))
    capture(repo, attachment=True, ident="b1b2c3d4", remove=("note", "text"))
    assert process(repo) == 0
    text = body_of((repo / "notes/2026-01-01-first.md").read_text())
    assert text == "\n\n# First\n\nFirst  \n  \n  \n  \nSecond\n"
    file = body_of((repo / "notes/2026-01-01-image-png.md").read_text())
    assert file == ("\n\n# image.png\n\n## Files\n\n"
                    "![image.png](<attachments/b1b2c3d4/image.png>)\n")


@pytest.mark.parametrize("extra", [{"note": "   "}, {"text": " \n "}])
def test_whitespace_only_content_is_still_processed(repo, extra):
    capture(repo, extra=extra)
    assert process(repo) == 0
    note, = (repo / "notes").glob("*.md")
    assert "\n\n\n" not in body_of(note.read_text()).strip("\n")


def test_filled_template_fields_keep_their_layout(repo):
    capture(repo)
    assert process(repo) == 0
    note = body_of((repo / "notes/2026-01-01-hello-world.md").read_text())
    assert note == "\n\n# Hello: world\n\nRemember this\n\nHello: world\n"


def test_size_limit_exact_boundary(repo):
    folder = capture(repo, attachment=True)
    (repo / "snapvault.yml").write_text(f"max_file_mb: {len(DATA) - 1}e-6\n")
    assert process(repo) == 1
    assert "size limit" in error_text(folder)
    (repo / "snapvault.yml").write_text(f"max_file_mb: {len(DATA)}e-6\n")
    assert process(repo) == 0
    assert (repo / "notes/attachments/a1b2c3d4/image.png").read_bytes() == DATA


@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf", "abc", "true"])
def test_invalid_size_config(repo, value):
    capture(repo)
    (repo / "snapvault.yml").write_text(f"max_file_mb: {value}\n")
    with pytest.raises(ValueError, match="max_file_mb"):
        process(repo)


def test_text_body_yaml_is_literal_while_body_is_escaped(repo):
    text = "a*b & c_d\n# <b>[x](y)</b>: 'quoted'"
    (repo / "templates/default.md").write_text(
        "---\nbody: {{body_yaml}}\n---\n{{user_note}}\n{{body}}\n")
    capture(repo, extra={"text": text})
    assert process(repo) == 0
    note, = (repo / "notes").glob("*.md")
    _, frontmatter, body = note.read_text().split("---\n", 2)
    assert yaml.safe_load(frontmatter) == {"body": text}
    assert r"a\*b &amp; c_d" in body
    assert "<b>" not in body


def test_total_attachment_size_limit(repo):
    names = ("a.png", "b.png", "c.png")
    folder = capture(repo, attachment=True, names=names)
    total = len(DATA) * 3
    (repo / "snapvault.yml").write_text(f"max_capture_mb: {total - 1}e-6\n")
    assert process(repo) == 1
    assert "total size limit" in error_text(folder)
    assert not (repo / "notes").exists()
    (repo / "snapvault.yml").write_text(f"max_capture_mb: {total}e-6\n")
    assert process(repo) == 0
    assert len(list((repo / "notes/attachments/a1b2c3d4").iterdir())) == 3


@pytest.mark.parametrize("title,slug", [
    ("Kapal\u0131\u00e7ar\u015f\u0131 I\u015f\u0131klar\u0131", "kapalicarsi-isiklari"),
    ("Stra\u00dfe", "strasse"), ("Sm\u00f8rrebr\u00f8d", "smorrebrod"), ("\u0141\u00f3d\u017a", "lodz"),
    ("\u00c6gir \u0110or\u0111e", "aegir-dorde"), ("Caf\u00e9", "cafe"),
])
def test_slug_keeps_letters_without_ascii_decomposition(repo, title, slug):
    capture(repo, extra={"text": title})
    assert process(repo) == 0
    assert [path.name for path in (repo / "notes").glob("*.md")] == [f"2026-01-01-{slug}.md"]


def test_attachment_count_limit(repo):
    names = ("a.png", "b.png", "c.png")
    folder = capture(repo, attachment=True, names=names)
    (repo / "snapvault.yml").write_text("max_attachments: 2\n")
    assert process(repo) == 1
    assert "Too many attachments" in error_text(folder)
    assert not (repo / "notes").exists()
    (repo / "snapvault.yml").write_text("max_attachments: 3\n")
    assert process(repo) == 0


def test_default_attachment_count_limit(repo):
    names = tuple(f"f{index}.png" for index in range(101))
    folder = capture(repo, attachment=True, names=names)
    assert process(repo) == 1
    assert "Too many attachments" in error_text(folder)


@pytest.mark.parametrize("key,value", [
    ("max_capture_mb", "0"), ("max_capture_mb", "abc"),
    ("max_attachments", "0"), ("max_attachments", "1.5"), ("max_attachments", "true"),
])
def test_invalid_capture_limit_config(repo, key, value):
    capture(repo)
    (repo / "snapvault.yml").write_text(f"{key}: {value}\n")
    with pytest.raises(ValueError, match=key):
        process(repo)


@pytest.mark.parametrize("dry_run", [False, True])
def test_folder_name_cannot_forge_workflow_commands(repo, capsys, dry_run):
    evil = repo / "inbox" / "bad\n::error::forged\r::add-mask::secret"
    evil.mkdir(parents=True)
    (evil / "READY").touch()
    assert process(repo, dry_run=dry_run) == 1
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1
    assert lines[0].startswith("Failed bad\\x0a::error::forged\\x0d::add-mask::secret")


def test_log_text_escapes_line_separators():
    assert processor.log_text("a\nb\u2028c\x1b[0m") == "a\\x0ab\\x2028c\\x1b[0m"


def test_obsidian_template(repo):
    capture(repo, attachment=True)
    (repo / "snapvault.yml").write_text("template: templates/examples/obsidian-inbox-card.md\n")
    assert process(repo) == 0
    note = (repo / "notes/2026-01-01-image-png.md").read_text()
    metadata = yaml.safe_load(note.split("---", 2)[1])
    assert metadata == {
        "tur": "yakala", "durum": "bekliyor", "kaynak_turu": "file",
        "baslik": "image.png", "yakalandi": "2026-01-01T12:30:00Z",
        "arac": "android", "uyari": [], "ek_urller": ["attachments/a1b2c3d4/image.png"],
    }
    assert "## Neden" in note and "Remember this" in note
    assert "## Dosyalar" in note and r"![image.png]" in note


def test_english_obsidian_template(repo):
    capture(repo, attachment=True)
    (repo / "snapvault.yml").write_text("template: templates/examples/obsidian.md\n")
    assert process(repo) == 0
    note = (repo / "notes/2026-01-01-image-png.md").read_text()
    metadata = yaml.safe_load(note.split("---", 2)[1])
    assert metadata == {
        "title": "image.png", "created": "2026-01-01T12:30:00Z", "source": "", "type": "file",
        "status": "inbox", "attachments": ["attachments/a1b2c3d4/image.png"], "warnings": [],
        "tags": ["snapvault"],
    }
    assert "Remember this" in note and r"![image.png]" in note


def test_default_template_with_yaml_special_characters(repo):
    capture(repo)
    assert process(repo) == 0
    note = (repo / "notes/2026-01-01-hello-world.md").read_text()
    metadata = yaml.safe_load(note.split("---", 2)[1])
    assert metadata["title"] == "Hello: world"
    assert metadata["source_type"] == "text"
    assert r"# Hello: world" in note


def test_invalid_checksum(repo):
    folder = capture(repo, attachment=True)
    (folder / "image.png").write_bytes(b"other bytes")
    assert process(repo) == 1
    assert "checksum mismatch" in error_text(folder)
    assert not (repo / "notes").exists()


# --- Path traversal -------------------------------------------------------------------

@pytest.mark.parametrize("name", [
    "../evil.png", "sub/x.png", "a\\b.png", "..", ".", "ready", "Capture.JSON",
    "error.md", "bad\nname.png", "bad\x00name.png", "x" * 256, "é" * 128,
])
def test_invalid_attachment_names_rejected(repo, name):
    folder = capture(repo, attachment=True, names=(name,))
    assert process(repo) == 1
    assert "attachment name" in error_text(folder)
    assert not (repo / "notes").exists()
    assert not (repo.parent / "evil.png").exists()


def test_duplicate_attachment_names_ignoring_case(repo):
    folder = capture(repo, attachment=True, names=("a.png", "A.png"))
    assert process(repo) == 1
    assert "duplicate" in error_text(folder)


@pytest.mark.parametrize("value,message", [
    ("../out", "stay inside"),
    ("/tmp/snapvault-test-out", "relative path"),
    (".github", "must not be inside"),
    ("inbox/notes", "must not be inside"),
    (".snapvault", "must not be inside"),
])
def test_unsafe_output_directories_rejected(repo, value, message):
    capture(repo)
    (repo / "snapvault.yml").write_text(f"notes_dir: {value}\n")
    with pytest.raises(ValueError, match=message):
        process(repo)


def test_unsafe_attachments_directory_rejected(repo):
    (repo / "snapvault.yml").write_text("attachments_dir: ../out\n")
    with pytest.raises(ValueError, match="stay inside"):
        process(repo)


def test_template_outside_repository_rejected(repo):
    (repo / "snapvault.yml").write_text("template: ../template.md\n")
    with pytest.raises(ValueError, match="stay inside"):
        process(repo)


def test_filename_pattern_cannot_escape_notes(repo):
    folder = capture(repo)
    (repo / "snapvault.yml").write_text('filename_pattern: "../{id}.md"\n')
    assert process(repo) == 1
    assert "stay inside" in error_text(folder)
    assert not (repo / "2026-01-01-hello-world.md").exists()


def test_absolute_filename_pattern_rejected(repo):
    folder = capture(repo)
    target = repo.parent / "absolute-pattern-test"
    (repo / "snapvault.yml").write_text(f'filename_pattern: "{target}/{{id}}.md"\n')
    assert process(repo) == 1
    assert "relative path" in error_text(folder)
    assert not target.exists()


def test_filename_pattern_must_be_markdown(repo):
    folder = capture(repo)
    (repo / "snapvault.yml").write_text('filename_pattern: "{id}.txt"\n')
    assert process(repo) == 1
    assert "Markdown" in error_text(folder)


# --- Symbolic links -------------------------------------------------------------------

def test_symlinked_inbox_is_refused(repo, outside):
    folder = capture(repo)
    shutil.move(repo / "inbox", outside / "inbox")
    (repo / "inbox").symlink_to(outside / "inbox")
    assert process(repo) == 1
    assert (outside / "inbox" / folder.name / "capture.json").exists()
    assert not (outside / "inbox" / folder.name / "ERROR.md").exists()
    assert not (repo / "notes").exists()


def test_symlinked_capture_folder_is_refused(repo, outside):
    folder = capture(repo)
    shutil.move(folder, outside / folder.name)
    (repo / "inbox" / folder.name).symlink_to(outside / folder.name)
    assert process(repo) == 1
    assert (outside / folder.name / "READY").exists()
    assert not (outside / folder.name / "ERROR.md").exists()
    assert not (repo / "notes").exists()


def test_broken_ready_symlink_is_reported(repo):
    folder = capture(repo)
    (folder / "READY").unlink()
    (folder / "READY").symlink_to(repo / "missing")
    assert process(repo) == 1
    assert "Missing or unsafe" in error_text(folder)


def test_ready_symlink_to_empty_file_is_reported(repo, outside):
    folder = capture(repo)
    (folder / "READY").unlink()
    (outside / "empty").touch()
    (folder / "READY").symlink_to(outside / "empty")
    assert process(repo) == 1
    assert "Missing or unsafe" in error_text(folder)
    assert not (repo / "notes").exists()


def test_symlinked_manifest_is_refused(repo, outside):
    folder = capture(repo)
    shutil.move(folder / "capture.json", outside / "capture.json")
    (folder / "capture.json").symlink_to(outside / "capture.json")
    assert process(repo) == 1
    assert "Missing or unsafe" in error_text(folder)


def test_symlinked_attachment_is_refused(repo, outside):
    folder = capture(repo, attachment=True)
    (outside / "image.png").write_bytes(DATA)
    (folder / "image.png").unlink()
    (folder / "image.png").symlink_to(outside / "image.png")
    assert process(repo) == 1
    assert "Missing or unsafe" in error_text(folder)
    assert not (repo / "notes").exists()


def test_error_report_does_not_follow_symlink(repo, outside):
    folder = capture(repo, attachment=True)
    (folder / "image.png").write_bytes(b"other bytes")
    victim = outside / "victim.txt"
    victim.write_text("keep")
    (folder / "ERROR.md").symlink_to(victim)
    assert process(repo) == 1
    assert victim.read_text() == "keep"
    assert not (folder / "ERROR.md").is_symlink()
    assert "checksum" in error_text(folder)


def test_temporary_file_symlinks_are_not_followed(repo, outside):
    capture(repo)
    victim = outside / "victim.txt"
    victim.write_text("keep")
    notes = repo / "notes"
    notes.mkdir()
    for name in ("2026-01-01-hello-world.md.snapvault-tmp", "ERROR.md.snapvault-tmp"):
        (notes / name).symlink_to(victim)
    assert process(repo) == 0
    assert victim.read_text() == "keep"
    assert "Hello: world" in (notes / "2026-01-01-hello-world.md").read_text()


def test_existing_note_symlink_is_never_written_through(repo, outside):
    folder = capture(repo)
    victim = outside / "victim.txt"
    victim.write_text("keep")
    (repo / "notes").mkdir()
    (repo / "notes/2026-01-01-hello-world.md").symlink_to(victim)
    assert process(repo) == 1
    assert victim.read_text() == "keep"
    assert "Symbolic links" in error_text(folder)


def test_symlinked_output_directories_are_refused(repo, outside):
    capture(repo)
    (repo / "notes").symlink_to(outside)
    with pytest.raises(ValueError, match="Symbolic links"):
        process(repo)
    assert list(outside.iterdir()) == []


def test_symlinked_attachment_directory_is_refused(repo, outside):
    capture(repo, attachment=True)
    (repo / "notes").mkdir()
    (repo / "notes/attachments").symlink_to(outside)
    with pytest.raises(ValueError, match="Symbolic links"):
        process(repo)
    assert list(outside.iterdir()) == []


def test_symlinked_state_directory_is_refused(repo, outside):
    folder = capture(repo)
    (repo / ".snapvault").symlink_to(outside)
    assert process(repo) == 1
    assert "Symbolic links" in error_text(folder)
    assert list(outside.iterdir()) == []


def test_symlinked_processed_directory_is_refused(repo, outside):
    folder = capture(repo)
    (repo / "snapvault.yml").write_text("after_process: move\n")
    (repo / "processed").symlink_to(outside)
    assert process(repo) == 1
    assert list(outside.iterdir()) == []
    assert folder.exists()


# --- Collisions, recovery and idempotency ----------------------------------------------

def test_filename_collision_does_not_overwrite(repo):
    (repo / "snapvault.yml").write_text('filename_pattern: "{title}.md"\n')
    first = capture(repo)
    second = capture(repo, timestamp="20260102T123000Z", ident="b1b2c3d4")
    assert process(repo) == 0
    note = repo / "notes/Hello-world.md"
    original = note.read_text()
    assert not first.exists()
    assert not second.exists()
    assert (repo / "notes/Hello-world-b1b2c3d4.md").exists()
    assert (repo / ".snapvault/processed/b1b2c3d4.json").exists()
    assert not list((repo / ".snapvault/processed").glob("*.pending"))
    assert note.read_text() == original


def test_pending_reservation_by_other_capture_blocks_target(repo):
    folder = capture(repo)
    state = repo / ".snapvault/processed"
    state.mkdir(parents=True)
    (state / "deadbeef.pending").write_text(json.dumps({"note": "notes/2026-01-01-hello-world.md"}))
    assert process(repo) == 0
    assert not folder.exists()
    assert (repo / "notes/2026-01-01-hello-world-a1b2c3d4.md").exists()
    assert not (repo / "notes/2026-01-01-hello-world.md").exists()


def test_failed_note_write_rolls_back_and_retries(repo, monkeypatch):
    folder = capture(repo, attachment=True)
    real = processor.atomic_write

    def failing(path, content, root, exclusive=False):
        if path.name == "2026-01-01-image-png.md":
            raise OSError("disk full")
        return real(path, content, root, exclusive)

    monkeypatch.setattr(processor, "atomic_write", failing)
    assert process(repo) == 1
    assert "disk full" in error_text(folder)
    assert not (repo / "notes/attachments/a1b2c3d4").exists()
    assert not (repo / "notes/2026-01-01-image-png.md").exists()
    assert list((repo / ".snapvault/processed").glob("*")) == []
    monkeypatch.undo()
    assert process(repo) == 0
    assert (repo / "notes/attachments/a1b2c3d4/image.png").read_bytes() == DATA
    assert (repo / ".snapvault/processed/a1b2c3d4.json").exists()


def test_partial_attachment_copy_rolls_back(repo, monkeypatch):
    folder = capture(repo, attachment=True, names=("one.png", "two.png"))
    real = processor.copy_regular
    calls = []

    def failing(source, destination, root):
        calls.append(source.name)
        if len(calls) == 2:
            raise OSError("interrupted")
        return real(source, destination, root)

    monkeypatch.setattr(processor, "copy_regular", failing)
    assert process(repo) == 1
    assert not (repo / "notes/attachments/a1b2c3d4").exists()
    assert not (repo / "notes/2026-01-01-image-png.md").exists()
    assert list((repo / ".snapvault/processed").glob("*")) == []
    monkeypatch.undo()
    assert process(repo) == 0
    assert not folder.exists()
    assert (repo / "notes/attachments/a1b2c3d4/two.png").read_bytes() == DATA


def test_recovery_from_crash_keeps_owned_note(repo):
    folder = capture(repo, attachment=True)
    notes = repo / "notes"
    (notes / "attachments/a1b2c3d4").mkdir(parents=True)
    (notes / "attachments/a1b2c3d4/image.png").write_bytes(DATA)
    existing = "previously written note\nRemember this\n"
    (notes / "custom.md").write_text(existing)
    state = repo / ".snapvault/processed"
    state.mkdir(parents=True)
    (state / "a1b2c3d4.pending").write_text(json.dumps({
        "capture_sha256": processor.capture_digest(validate(folder, 10**9)),
        "note": "notes/custom.md", "sha256": hashlib.sha256(existing.encode()).hexdigest(),
        "files": {"notes/custom.md": hashlib.sha256(existing.encode()).hexdigest(),
                  "notes/attachments/a1b2c3d4/image.png": hashlib.sha256(DATA).hexdigest()},
    }))
    assert process(repo) == 0
    assert (notes / "custom.md").read_text() == existing
    assert (notes / "attachments/a1b2c3d4/image.png").read_bytes() == DATA
    assert (state / "a1b2c3d4.json").exists()
    assert not (state / "a1b2c3d4.pending").exists()
    assert not folder.exists()


def test_recovery_writes_note_when_crash_happened_before_it(repo):
    folder = capture(repo)
    state = repo / ".snapvault/processed"
    state.mkdir(parents=True)
    (state / "a1b2c3d4.pending").write_text(json.dumps({
        "note": "notes/chosen.md",
        "capture_sha256": processor.capture_digest(validate(folder, 10**9)),
    }))
    assert process(repo) == 0
    assert "Hello: world" in (repo / "notes/chosen.md").read_text()
    assert (state / "a1b2c3d4.json").exists()


def test_pending_record_never_overwrites_foreign_note(repo):
    folder = capture(repo)
    notes = repo / "notes"
    notes.mkdir()
    (notes / "mine.md").write_text("precious")
    state = repo / ".snapvault/processed"
    state.mkdir(parents=True)
    (state / "a1b2c3d4.pending").write_text(json.dumps({
        "capture_sha256": processor.capture_digest(validate(folder, 10**9)),
        "note": "notes/mine.md", "sha256": hashlib.sha256(b"other").hexdigest(),
    }))
    assert process(repo) == 1
    assert (notes / "mine.md").read_text() == "precious"
    assert "not owned" in error_text(folder)
    assert (state / "a1b2c3d4.pending").exists()


def test_pending_record_without_hash_never_overwrites_note(repo):
    folder = capture(repo)
    (repo / "notes").mkdir()
    (repo / "notes/mine.md").write_text("precious")
    state = repo / ".snapvault/processed"
    state.mkdir(parents=True)
    (state / "a1b2c3d4.pending").write_text(json.dumps({
        "note": "notes/mine.md",
        "capture_sha256": processor.capture_digest(validate(folder, 10**9)),
    }))
    assert process(repo) == 1
    assert (repo / "notes/mine.md").read_text() == "precious"
    assert "not owned" in error_text(folder)


@pytest.mark.parametrize("record", [
    {"note": "README.md"}, {"note": "../outside.md"}, {"note": "/etc/passwd"},
    {"note": 5}, ["not", "a", "mapping"], "garbage",
])
def test_malicious_pending_records_are_rejected(repo, record):
    folder = capture(repo)
    (repo / "README.md").write_text("readme")
    state = repo / ".snapvault/processed"
    state.mkdir(parents=True)
    (state / "a1b2c3d4.pending").write_text(
        record if isinstance(record, str) else json.dumps(record)
    )
    assert process(repo) == 1
    assert (repo / "README.md").read_text() == "readme"
    assert error_text(folder)
    assert not (repo.parent / "outside.md").exists()


def test_move_mode_resubmission_is_idempotent(repo):
    (repo / "snapvault.yml").write_text("after_process: move\n")
    folder = capture(repo)
    assert process(repo) == 0
    archived = repo / "processed" / folder.name
    assert (archived / "capture.json").exists()
    note = repo / "notes/2026-01-01-hello-world.md"
    original = note.read_text()
    capture(repo)
    assert process(repo) == 0
    assert not folder.exists()
    assert (archived / "capture.json").exists()
    assert note.read_text() == original
    assert process(repo) == 0


def test_same_id_different_content_is_reported_not_deleted(repo):
    capture(repo)
    assert process(repo) == 0
    note = repo / "notes/2026-01-01-hello-world.md"
    original = note.read_text()
    folder = capture(repo, extra={"text": "Completely different text"})
    assert process(repo, dry_run=True) == 1
    assert folder.exists()
    assert process(repo) == 1
    assert "different content" in error_text(folder)
    assert (folder / "capture.json").exists()
    assert note.read_text() == original
    assert len(list((repo / "notes").glob("*.md"))) == 1


def test_same_id_different_attachment_is_reported(repo):
    capture(repo, attachment=True)
    assert process(repo) == 0
    folder = capture(repo, attachment=True, names=("other.png",))
    assert process(repo) == 1
    assert "different content" in error_text(folder)


@pytest.mark.parametrize("record", ["missing", "invalid", "broken", "unreadable"])
@pytest.mark.parametrize("suffix", ["json", "pending"])
def test_invalid_capture_record_never_deletes_capture(repo, record, suffix):
    folder = capture(repo)
    marker = repo / f".snapvault/processed/a1b2c3d4.{suffix}"
    marker.parent.mkdir(parents=True)
    if record == "unreadable":
        marker.mkdir()
    else:
        payload = {"note": "notes/chosen.md"}
        if record == "invalid":
            payload["capture_sha256"] = "bad"
        marker.write_text("{" if record == "broken" else json.dumps(payload))
    assert process(repo) == 1
    assert folder.exists()
    assert error_text(folder)


@pytest.mark.parametrize("change", ["bytes", "order"])
def test_same_id_changed_attachment_manifest(repo, change):
    capture(repo, attachment=True, names=("one.png", "two.png"))
    assert process(repo) == 0
    folder = capture(repo, attachment=True, names=("one.png", "two.png"))
    manifest = json.loads((folder / "capture.json").read_text())
    if change == "bytes":
        data = b"different bytes"
        (folder / "one.png").write_bytes(data)
        manifest["files"][0].update(size=len(data), sha256=hashlib.sha256(data).hexdigest())
    else:
        manifest["files"].reverse()
    (folder / "capture.json").write_text(json.dumps(manifest))
    assert process(repo) == 1
    assert "different content" in error_text(folder)
    assert folder.exists()


def test_pending_with_different_manifest_never_adopts_note(repo):
    capture(repo)
    assert process(repo) == 0
    marker = repo / ".snapvault/processed/a1b2c3d4.json"
    pending = marker.with_suffix(".pending")
    marker.rename(pending)
    original = pending.read_bytes()
    folder = capture(repo, extra={"text": "different text"})
    assert process(repo) == 1
    assert "different content" in error_text(folder)
    assert folder.exists()
    assert pending.read_bytes() == original
    assert not marker.exists()


def test_repeated_failure_warns_and_changed_capture_fails_again(repo, capsys):
    capture(repo)
    assert process(repo) == 0
    folder = capture(repo, extra={"text": "different text"})
    assert process(repo) == 1
    capsys.readouterr()
    good = capture(repo, ident="00000002")
    assert process(repo) == 0
    assert "::warning::" in capsys.readouterr().out
    assert not good.exists()
    (folder / "ERROR.md").unlink()
    assert process(repo) == 1
    manifest = json.loads((folder / "capture.json").read_text())
    manifest["text"] = "another different text"
    (folder / "capture.json").write_text(json.dumps(manifest))
    assert process(repo) == 1
    shutil.rmtree(folder)
    assert process(repo) == 0


def test_move_cleanup_retries_after_interruption(repo, monkeypatch):
    (repo / "snapvault.yml").write_text("after_process: move\n")
    folder = capture(repo)
    monkeypatch.setattr(processor, "cleanup", lambda *args: (_ for _ in ()).throw(OSError("x")))
    assert process(repo) == 1
    assert (repo / ".snapvault/processed/a1b2c3d4.json").exists()
    assert folder.exists()
    monkeypatch.undo()
    assert process(repo) == 0
    assert (repo / "processed" / folder.name / "capture.json").exists()
    assert not folder.exists()


def test_error_report_failure_does_not_stop_other_captures(repo, monkeypatch):
    bad = capture(repo, attachment=True, timestamp="20260101T000000Z", ident="00000001")
    (bad / "image.png").write_bytes(b"tampered")
    good = capture(repo, timestamp="20260102T000000Z", ident="00000002")
    real = processor.atomic_write

    def failing(path, content, root, exclusive=False):
        if path.name == "ERROR.md":
            raise OSError("read-only")
        return real(path, content, root, exclusive)

    monkeypatch.setattr(processor, "atomic_write", failing)
    assert process(repo) == 1
    assert not (bad / "ERROR.md").exists()
    assert (repo / "notes/2026-01-02-hello-world.md").exists()
    assert not good.exists()


def test_one_invalid_capture_does_not_block_valid_one(repo):
    bad = capture(repo, timestamp="20260101T000000Z", ident="00000001", remove=("client",))
    capture(repo, timestamp="20260102T000000Z", ident="00000002")
    assert process(repo) == 1
    assert "client" in error_text(bad)
    assert (repo / "notes/2026-01-02-hello-world.md").exists()


def test_missing_field_message(repo):
    folder = capture(repo, remove=("created_at",))
    assert process(repo) == 1
    assert r"created_at" in error_text(folder)


def test_oversized_manifest_rejected(repo):
    folder = capture(repo, extra={"note": "x" * 1_100_000})
    assert process(repo) == 1
    assert "too large" in error_text(folder)


def test_unknown_template_field_is_reported(repo):
    folder = capture(repo)
    (repo / "templates/bad.md").write_text("{{nope}}\n")
    (repo / "snapvault.yml").write_text("template: templates/bad.md\n")
    assert process(repo) == 1
    assert "nope" in error_text(folder)
    assert not (repo / "notes/2026-01-01-hello-world.md").exists()


# --- File names and Unicode ---------------------------------------------------------------

@pytest.mark.parametrize("char", ["ğ", "漢", "😀"])
def test_long_unicode_title_is_truncated_by_bytes(repo, char):
    capture(repo, extra={"text": char * 200})
    (repo / "snapvault.yml").write_text('filename_pattern: "{title}.md"\n')
    assert process(repo) == 0
    (note,) = (repo / "notes").glob("*.md")
    assert len(note.stem.encode("utf-8")) <= 80
    assert len(note.name.encode("utf-8")) <= 255
    assert note.stem.strip("-")


def test_title_without_word_characters_gets_default_name(repo):
    capture(repo, extra={"text": "!!! ???"})
    (repo / "snapvault.yml").write_text('filename_pattern: "{title}.md"\n')
    assert process(repo) == 0
    assert (repo / "notes/capture.md").exists()


def test_generated_filename_over_byte_limit_is_rejected(repo):
    folder = capture(repo, extra={"text": "漢" * 100})
    (repo / "snapvault.yml").write_text('filename_pattern: "{title}{title}{title}{title}.md"\n')
    assert process(repo) == 1
    assert "too long" in error_text(folder)


def test_frontmatter_survives_special_unicode(repo):
    platform = "a\x85b\x7fc\u2028d\u2029e\ufeff f: g # h \U0001f600 ü\x1b"
    capture(repo, extra={"client": {"name": "T", "version": "1", "platform": platform}})
    assert process(repo) == 0
    note = (repo / "notes/2026-01-01-hello-world.md").read_text()
    assert yaml.safe_load(note.split("---", 2)[1])["platform"] == platform.replace("\x7f", "").replace("\x1b", "")
    assert "\x7f" not in note and "\x85" not in note


# --- Markdown safety -----------------------------------------------------------------------

def test_user_and_extractor_text_cannot_inject_html_or_unsafe_links(repo):
    text = (
        "<script>alert(1)</script> [x](javascript:alert(1))\n"
        "<img src=x onerror=alert(1)> ![i](data:text/html;base64,AAAA)\n"
        "&lt;script&gt; [r][ref]\n\n[ref]: javascript:alert(2)"
    )
    capture(repo, attachment=True, names=("<b>x.png",),
            extra={"kind": "text", "text": text, "note": "<b>hi</b> [y](data:text/html,x)"})
    assert process(repo) == 0
    note = (repo / "notes/2026-01-01-script-alert-1-script-x-javascript-alert-1.md").read_text()
    body = body_of(note).lower()
    assert "<script" not in body and "<img" not in body and "<b>" not in body
    assert "javascript:" not in body and "data:text" not in body
    assert "&lt;script" in body
    assert r"\[x\]\(" in body and r"\[ref\]\:" in body
    assert r"&lt;b&gt;x.png" in body
    assert yaml.safe_load(note.split("---", 2)[1])["title"].startswith("<script>")


def test_url_note_title_cannot_start_new_markdown_block(repo):
    capture(repo, extra={"text": "first\nsecond"})
    assert process(repo) == 0
    assert "# first\n" in (repo / "notes/2026-01-01-first.md").read_text()


class FakeResponse:
    def __init__(self, text):
        self.text = text

    def raise_for_status(self):
        pass


class FakeHTTP:
    def __init__(self, text):
        self.text = text

    def get(self, url, **kwargs):
        return FakeResponse(self.text)


def test_article_html_character_references_cannot_become_tags(repo):
    capture(repo, extra={"kind": "url", "url": "https://example.org/story"}, remove=("text",))
    html = (
        "<html><head><title>T &lt;script&gt;alert(1)&lt;/script&gt;</title></head><body>"
        "<p>&lt;img src=x onerror=alert(1)&gt; [x](javascript:alert(1))</p></body></html>"
    )
    assert process(repo, http=FakeHTTP(html)) == 0
    note = (repo / "notes/2026-01-01-t-script-alert-1-script.md").read_text()
    body = body_of(note).lower()
    assert "<script" not in body and "<img" not in body and "javascript:" not in body


# --- Contract ------------------------------------------------------------------------------

SCHEMA = json.loads((ROOT / "spec/capture.schema.json").read_text())


def schema_matches(pattern, value):
    # JSON Schema (ECMA-262) `$` does not match before a trailing newline.
    return re.search(pattern.replace("$", r"\Z"), value) is not None


@pytest.mark.parametrize("url", [
    "https://example.org/a", "http://example.org", "HTTP://example.org", "ftp://example.org",
    "https://exa mple.org", "javascript:alert(1)", "https://", "https://a.b/\n", "https:///x",
])
def test_url_rules_match_schema(repo, url):
    folder = capture(repo, extra={"kind": "url", "url": url}, remove=("text",))
    try:
        validate(folder, 10**9)
        accepted = True
    except ValueError:
        accepted = False
    schema_ok = Draft202012Validator(SCHEMA).is_valid(
        json.loads((folder / "capture.json").read_text())
    )
    assert accepted == schema_ok


@pytest.mark.parametrize("name", [
    "ok.png", "a b.png", "ünï.png", "../x", "a/b", "a\\b", ".", "..", "READY",
    "capture.json", "ERROR.md", "bad\x01.png", "bad\x7f.png", "",
])
def test_attachment_name_rules_match_schema(name):
    item = SCHEMA["properties"]["files"]["items"]["properties"]["name"]
    schema_ok = (
        len(name) >= item["minLength"] and schema_matches(item["pattern"], name)
        and name not in item["not"]["enum"]
    )
    assert valid_name(name) == schema_ok


def test_schema_documents_extra_name_validation():
    assert "unique" in SCHEMA["properties"]["files"]["$comment"]


@pytest.mark.parametrize("key,pattern_key", [("id", "id"), ("created_at", "created_at")])
def test_identifier_and_time_rules_match_schema(repo, key, pattern_key):
    pattern = SCHEMA["properties"][pattern_key]["pattern"]
    values = {
        "id": ["a1b2c3d4", "A1B2C3D4", "a1b2c3d", "a1b2c3d45", "a1b2c3d4\n", "g1b2c3d4"],
        "created_at": ["2026-01-01T12:30:00Z", "2026-01-01T12:30:00+00:00", "2026-01-01 12:30:00Z",
                       "2026-01-01T12:30:00Z\n"],
    }[key]
    for value in values:
        folder = capture(repo)
        manifest = json.loads((folder / "capture.json").read_text())
        manifest[key] = value
        (folder / "capture.json").write_text(json.dumps(manifest))
        try:
            validate(folder, 10**9)
            accepted = True
        except (ValueError, KeyError):
            accepted = False
        # Folder names are tied to the manifest, so only rejections are compared here.
        assert not accepted or schema_matches(pattern, value)
        shutil.rmtree(folder)


def test_spec_example_manifest_is_valid(repo):
    spec = (ROOT / "SPEC.md").read_text()
    manifest = json.loads(re.search(r"```json\n(.*?)\n```", spec, re.DOTALL)[1])
    folder = repo / "inbox" / "20260101T123000Z-a1b2c3d4"
    folder.mkdir(parents=True)
    (folder / "capture.json").write_text(json.dumps(manifest))
    (folder / "READY").touch()
    assert validate(folder, 10**9)["kind"] == "url"
    for required in SCHEMA["required"]:
        assert required in manifest


@pytest.mark.parametrize("key", ["schema_version", "id", "created_at", "client", "kind", "files"])
def test_required_fields_are_enforced(repo, key):
    folder = capture(repo, remove=(key,))
    assert process(repo) == 1
    assert error_text(folder)


def test_output_configuration_rejects_protected_directory(repo):
    (repo / "snapvault.yml").write_text("notes_dir: .github/workflows\n")
    with pytest.raises(ValueError, match="must not be inside"):
        load_config(repo)


def test_schema_examples(repo):
    Draft202012Validator.check_schema(SCHEMA)
    validator = Draft202012Validator(SCHEMA)
    example = (ROOT / "SPEC.md").read_text().split("```json\n")[1].split("```")[0]
    validator.validate(json.loads(example))
    for kwargs in ({}, {"attachment": True}, {"extra": {"kind": "url",
                                                         "url": "https://example.org"}}):
        folder = capture(repo, **kwargs)
        validator.validate(json.loads((folder / "capture.json").read_text()))
        shutil.rmtree(folder)


def test_existing_attachment_survives_failure(repo):
    folder = capture(repo, attachment=True)
    target = repo / "notes/attachments/a1b2c3d4/image.png"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"foreign")
    assert process(repo) == 1
    assert target.read_bytes() == b"foreign"
    assert folder.exists()


def test_pending_symlink_rejected(repo, outside):
    folder = capture(repo)
    record = outside / "record"
    record.write_text('{"note":"notes/chosen.md"}')
    pending = repo / ".snapvault/processed/a1b2c3d4.pending"
    pending.parent.mkdir(parents=True)
    pending.symlink_to(record)
    assert process(repo) == 1
    assert folder.exists()
    assert pending.is_symlink()


def test_rollback_continues_when_created_file_disappears(repo, monkeypatch):
    folder = capture(repo, attachment=True, names=("one.png", "two.png"))
    real = processor.atomic_write

    def failing(path, content, root, exclusive=False):
        if path.name == "2026-01-01-one-png.md":
            (repo / "notes/attachments/a1b2c3d4/one.png").unlink()
            raise OSError("original failure")
        return real(path, content, root, exclusive)

    monkeypatch.setattr(processor, "atomic_write", failing)
    assert process(repo) == 1
    assert "original failure" in error_text(folder)
    assert not (repo / "notes/attachments/a1b2c3d4/two.png").exists()
    assert not list((repo / ".snapvault/processed").glob("*.pending"))


@pytest.mark.parametrize("embed", [True, False])
def test_remote_image_config(repo, embed):
    capture(repo, extra={"kind": "url", "url": "https://example.org/story"}, remove=("text",))
    (repo / "snapvault.yml").write_text(f"embed_remote_images: {str(embed).lower()}\n")
    assert process(repo, http=FakeHTTP('<main><img src="/pixel" alt="picture"></main>')) == 0
    output = (repo / "notes/2026-01-01-example-org-story.md").read_text()
    expected = "![picture]" if embed else "[Image: picture]"
    assert expected + "(<https://example.org/pixel>)" in output


def test_processor_limits_title_metadata_and_total_output():
    from snapvault.models import Note
    from snapvault.processor import render
    from snapvault.render import Paragraph, Text

    note = Note("x" * 5000, [Paragraph([Text("&" * 190_000)]) for _ in range(12)],
                {"value": "y" * 300_000})
    capture_data = {"id": "a1b2c3d4", "created_at": "2026-01-01T00:00:00Z",
                    "client": {"platform": "test"}}
    template = "---\ntitle: {{title_yaml}}\nmetadata: {{metadata_yaml}}\n---\n{{body}}\n{{body}}"
    output = render(template, capture_data, note, "article", [])
    raw = yaml.safe_load(output.split("---", 2)[1])
    assert raw["title"] == "x" * 300
    assert raw["metadata"] == {"truncated": True}
    assert len(output.encode("utf-8")) <= 4_000_000
    assert "(Content truncated.)" in output

@pytest.mark.parametrize("template,key", [
    ("templates/default.md", "warnings"),
    ("templates/examples/obsidian.md", "warnings"),
    ("templates/examples/obsidian-inbox-card.md", "uyari"),
])
def test_fallback_warning_and_configured_agent(repo, capsys, template, key):
    import requests

    class Offline:
        def get(self, url, **kwargs):
            assert kwargs["headers"]["User-Agent"] == "Example/1"
            raise requests.Timeout("https://10.0.0.1/?token=secret")

    capture(repo, extra={
        "kind": "url", "url": "https://en.wikipedia.org/wiki/Markdown?token=secret",
    })
    (repo / "snapvault.yml").write_text(f"template: {template}\nuser_agent: Example/1\n")
    assert process(repo, http=Offline()) == 0
    note = (repo / "notes/2026-01-01-en-wikipedia-org-markdown.md").read_text()
    frontmatter = yaml.safe_load(note.split("---", 2)[1])
    assert frontmatter[key] == ["fetch failed: timeout"]
    assert frontmatter.get("title", frontmatter.get("baslik")) == "en.wikipedia.org — Markdown"
    output = capsys.readouterr().out
    assert "::warning::fetch failed: timeout" in output
    assert "secret" not in output and "10.0.0.1" not in output


def test_default_slug_and_collision(repo):
    capture(repo, extra={"text": "Café — Hello, WORLD!"})
    capture(repo, ident="b1b2c3d4", extra={"text": "Café — Hello, WORLD!"})
    capture(repo, ident="c1b2c3d4", extra={"text": "漢字!"})
    capture(repo, ident="d1b2c3d4", extra={"text": "A" * 100})
    assert process(repo) == 0
    assert {p.name for p in (repo / "notes").glob("*.md")} == {
        "2026-01-01-cafe-hello-world.md",
        "2026-01-01-cafe-hello-world-b1b2c3d4.md",
        "2026-01-01-c1b2c3d4.md",
        "2026-01-01-" + "a" * 80 + ".md",
    }


@pytest.mark.parametrize("field", ["text", "note"])
def test_large_user_content_survives_capture_cleanup(repo, field):
    content = "x" * 899_980 + " END OF USER CONTENT"
    folder = capture(repo, extra={field: content})
    assert process(repo) == 0
    output = next((repo / "notes").glob("*.md")).read_text()
    assert content in output
    assert "(Content truncated.)" not in output
    assert not folder.exists()


@pytest.mark.parametrize("field", ["text", "note"])
def test_large_escaped_user_content_survives_capture_cleanup(repo, field):
    import time

    from snapvault.render import escape_text

    content = ("&" * 85 + "<>{}[]*_`%~=#") * 10_000 + " END OF USER CONTENT"
    folder = capture(repo, extra={field: content})
    assert (folder / "capture.json").stat().st_size < processor.MANIFEST_LIMIT
    start = time.monotonic()
    assert process(repo) == 0
    assert time.monotonic() - start < 10
    output = next((repo / "notes").glob("*.md")).read_text()
    assert len(output.encode("utf-8")) > processor.OUTPUT_LIMIT
    assert escape_text(content) in output
    assert not folder.exists()


@pytest.mark.parametrize("missing,template", [
    ("body", "{{title}}\n{{user_note}}"),
    ("user_note", "{{title}}\n{{body}}"),
])
def test_template_missing_user_content_preserves_capture(repo, missing, template):
    folder = capture(repo)
    (repo / "templates/default.md").write_text(template)
    assert process(repo) == 1
    assert missing in error_text(folder)
    assert (folder / "capture.json").exists()
    assert (folder / "READY").exists()
    assert not list((repo / "notes").glob("*.md"))


def test_oversized_user_note_does_not_disappear_with_remote_body():
    from snapvault.models import Note
    from snapvault.render import Paragraph, Text

    content = "&" * 900_000 + " END OF USER NOTE"
    capture_data = {"id": "a1b2c3d4", "created_at": "2026-01-01T00:00:00Z",
                    "client": {"platform": "test"}, "kind": "url",
                    "url": "https://example.org/article", "note": content}
    note = Note("Article", [Paragraph([Text("Remote content")])])
    output = processor.render("{{source_section}}\n{{user_note}}\n{{body}}",
                              capture_data, note, "article", [])
    assert "&amp;" * 900_000 + " END OF USER NOTE" in output
    assert capture_data["url"] in output
    assert "(Content truncated.)" in output


def test_template_yaml_fields_preserve_user_content(repo):
    folder = capture(repo)
    (repo / "templates/default.md").write_text(
        "---\ntext: {{body_yaml}}\nnote: {{user_note_yaml}}\n---\n"
    )
    assert process(repo) == 0
    output = next((repo / "notes").glob("*.md")).read_text()
    assert yaml.safe_load(output.split("---")[1]) == {
        "text": "Hello: world", "note": "Remember this",
    }
    assert not folder.exists()


@pytest.mark.parametrize("suffix", ["json", "pending"])
def test_legacy_incomplete_note_keeps_capture(repo, suffix):
    content = "x" * 900_000 + " END"
    folder = capture(repo, extra={"text": content})
    target = repo / "notes" / "old.md"
    target.parent.mkdir()
    target.write_text("Remember this\n" + content[:200_000] + "\n(Content truncated.)")
    record = repo / ".snapvault" / "processed" / f"a1b2c3d4.{suffix}"
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({
        "capture_sha256": processor.capture_digest(validate(folder, 10**9)),
        "note": "notes/old.md",
        "sha256": processor.file_digest(target),
    }))
    assert process(repo) == 1
    assert folder.exists()
    assert "complete body" in error_text(folder)
    assert record.exists()
