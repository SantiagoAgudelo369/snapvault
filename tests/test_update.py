import os
import subprocess
import sys

import pytest

from snapvault import update as updater
from snapvault.__main__ import main
from snapvault.update import make_plan, parse_version, update

OLD = {
    "pyproject.toml": '[project]\nname = "snapvault"\nversion = "0.1.0"\n',
    "snapvault.yml": "after_process: delete\n",
    "templates/default.md": "{{body}}\n",
    "snapvault/core.py": "old\n",
    "snapvault/gone.py": "gone\n",
    ".github/workflows/process.yml": "old\n",
    "docs/guide.md": "old guide\n",
    "tests/test_core.py": "old test\n",
    "README.md": "old readme\n",
}
NEW = {
    **{path: text for path, text in OLD.items() if path != "snapvault/gone.py"},
    "pyproject.toml": '[project]\nname = "snapvault"\nversion = "0.2.0"\n',
    "snapvault/core.py": "new\n",
    "snapvault/added.py": "added\n",
    "docs/guide.md": "new guide\n",
    "tests/test_added.py": "added test\n",
    "README.md": "new readme\n",
}


def git(folder, *args):
    return subprocess.check_output(["git", "-C", str(folder), *args], text=True).strip()


def write(folder, files):
    for path, text in files.items():
        (folder / path).parent.mkdir(parents=True, exist_ok=True)
        (folder / path).write_text(text)


def commit(folder, message="change"):
    git(folder, "add", "-A")
    git(folder, "commit", "-q", "-m", message)


def create(folder, files):
    folder.mkdir()
    git(folder, "init", "-q", "-b", "main")
    git(folder, "config", "user.name", "Test")
    git(folder, "config", "user.email", "test@example.org")
    write(folder, files)
    commit(folder, "Initial commit")
    return folder


def release(folder, version):
    write(folder, {"pyproject.toml": f'[project]\nname = "snapvault"\nversion = "{version}"\n'})
    commit(folder)
    git(folder, "tag", f"v{version}")


@pytest.fixture
def upstream(tmp_path):
    folder = create(tmp_path / "upstream", OLD)
    git(folder, "tag", "v0.1.0")
    write(folder, {"snapvault/core.py": "between releases\n"})
    commit(folder)
    write(folder, NEW)
    (folder / "snapvault/gone.py").unlink()
    (folder / "run.sh").write_text("#!/bin/sh\n")
    (folder / "run.sh").chmod(0o755)
    commit(folder)
    git(folder, "tag", "v0.2.0")
    git(folder, "tag", "nightly")
    write(folder, {"snapvault/core.py": "unreleased\n"})
    commit(folder)
    return folder


@pytest.fixture
def mine(tmp_path):
    folder = create(tmp_path / "mine", OLD)
    write(folder, {
        "inbox/a/capture.json": "{}\n",
        "notes/a.md": "my note\n",
        "processed/b/capture.json": "{}\n",
        ".snapvault/processed/b.json": "{}\n",
        "snapvault/extractors/mine.py": "my extractor\n",
    })
    commit(folder)
    return folder


def files(folder):
    return {path: (folder / path).read_text() for path in git(folder, "ls-files").splitlines()}


def test_preview_changes_nothing(upstream, mine, capsys):
    before, head = files(mine), git(mine, "rev-parse", "HEAD")
    assert update(mine, upstream=str(upstream)) == 0
    output = capsys.readouterr().out
    assert "This repository: v0.1.0. Release: v0.2.0." in output
    assert "+ snapvault/added.py" in output
    assert "~ snapvault/core.py" in output
    assert "- snapvault/gone.py" in output
    assert "--apply" in output
    assert files(mine) == before
    assert git(mine, "rev-parse", "HEAD") == head
    assert git(mine, "status", "--porcelain") == ""


def test_apply_makes_one_revertible_commit(upstream, mine, capsys):
    before, head = files(mine), git(mine, "rev-parse", "HEAD")
    assert update(mine, apply_changes=True, upstream=str(upstream)) == 0
    own = {path: text for path, text in before.items() if path not in OLD}
    assert files(mine) == {**NEW, **own, "run.sh": "#!/bin/sh\n"}
    assert git(mine, "rev-parse", "HEAD~1") == head
    assert git(mine, "log", "-1", "--format=%s") == "Update snapvault to v0.2.0"
    assert git(mine, "status", "--porcelain") == ""
    assert git(mine, "ls-files", "-s", "run.sh").startswith("100755")
    capsys.readouterr()

    assert update(mine, apply_changes=True, upstream=str(upstream)) == 0
    assert "Nothing to update." in capsys.readouterr().out
    git(mine, "revert", "--no-edit", "HEAD")
    assert files(mine) == before


def test_repository_made_between_releases(upstream, mine):
    write(mine, {"snapvault/core.py": "between releases\n"})
    commit(mine)
    assert update(mine, apply_changes=True, upstream=str(upstream)) == 0
    assert (mine / "snapvault/core.py").read_text() == "new\n"


def test_settings_and_templates_are_reported_and_kept(upstream, mine, capsys):
    write(upstream, {"snapvault.yml": "after_process: move\n", "templates/extra.md": "extra\n"})
    release(upstream, "0.3.0")
    write(mine, {"templates/default.md": "my template\n"})
    commit(mine)
    assert update(mine, apply_changes=True, upstream=str(upstream)) == 0
    output = capsys.readouterr().out.split("Your settings and templates stay as they are.")[1]
    assert "snapvault.yml" in output
    assert "templates/extra.md" in output
    assert "templates/default.md" not in output  # The release did not change it.
    assert (mine / "snapvault.yml").read_text() == "after_process: delete\n"
    assert (mine / "templates/default.md").read_text() == "my template\n"
    assert not (mine / "templates/extra.md").exists()


def test_custom_notes_directory_is_never_touched(upstream, mine):
    write(mine, {"snapvault.yml": "notes_dir: docs\nattachments_dir: docs/files\n"})
    commit(mine)
    assert update(mine, apply_changes=True, upstream=str(upstream)) == 0
    assert (mine / "docs/guide.md").read_text() == "old guide\n"


def test_edited_file_outside_the_processor_is_kept(upstream, mine, capsys):
    write(mine, {"README.md": "my readme\n"})
    commit(mine)
    assert update(mine, apply_changes=True, upstream=str(upstream)) == 0
    assert "stay as they are:\n    README.md" in capsys.readouterr().out
    assert (mine / "README.md").read_text() == "my readme\n"
    assert (mine / "snapvault/core.py").read_text() == "new\n"


def test_edited_processor_file_stops_the_update(upstream, mine, capsys):
    write(mine, {"snapvault/core.py": "my edit\n"})
    commit(mine)
    before, head = files(mine), git(mine, "rev-parse", "HEAD")
    assert update(mine, apply_changes=True, upstream=str(upstream)) == 1
    assert "! snapvault/core.py" in capsys.readouterr().out
    assert files(mine) == before
    assert git(mine, "rev-parse", "HEAD") == head

    assert update(mine, apply_changes=True, overwrite=True, upstream=str(upstream)) == 0
    assert (mine / "snapvault/core.py").read_text() == "new\n"
    assert git(mine, "show", "HEAD~1:snapvault/core.py") == "my edit"


def test_edited_processor_file_the_release_does_not_change_is_kept(upstream, mine):
    write(mine, {".github/workflows/process.yml": "my workflow\n"})
    commit(mine)
    assert update(mine, apply_changes=True, overwrite=True, upstream=str(upstream)) == 0
    assert (mine / ".github/workflows/process.yml").read_text() == "my workflow\n"


def test_removed_files_and_folders_stay_removed(upstream, mine):
    git(mine, "rm", "-rq", "tests", "docs/guide.md", "README.md")
    commit(mine)
    assert update(mine, apply_changes=True, upstream=str(upstream)) == 0
    assert not (mine / "tests").exists()
    assert not (mine / "docs/guide.md").exists()
    assert not (mine / "README.md").exists()
    assert (mine / "snapvault/added.py").exists()


def test_chosen_release_and_no_downgrade(upstream, mine, capsys):
    assert update(mine, to="0.1.0", upstream=str(upstream)) == 0
    assert "Nothing to update." in capsys.readouterr().out
    assert update(mine, to="v0.2.0", apply_changes=True, upstream=str(upstream)) == 0
    with pytest.raises(ValueError, match="newer than v0.1.0"):
        update(mine, to="v0.1.0", upstream=str(upstream))
    with pytest.raises(ValueError, match="git clone failed"):
        update(mine, to="v9.9.9", upstream=str(upstream))


@pytest.mark.parametrize("text", ["main", "0.2", "--upload-pack=x", "v1.2.3-rc1", ""])
def test_only_release_versions_are_accepted(text):
    with pytest.raises(ValueError, match="Not a release version"):
        parse_version(text)


def test_versions_are_compared_as_numbers(upstream):
    git(upstream, "tag", "v0.10.0")
    assert updater.latest_release(str(upstream)) == (0, 10, 0)


def test_refuses_unsuitable_repositories(upstream, mine, tmp_path):
    (mine / "README.md").write_text("not committed\n")
    with pytest.raises(ValueError, match="local changes"):
        update(mine, upstream=str(upstream))
    git(mine, "checkout", "-q", "README.md")
    with pytest.raises(ValueError, match="top folder"):
        update(mine / "docs", upstream=str(upstream))
    git(mine, "checkout", "-q", "--detach")
    with pytest.raises(ValueError, match="Check out a branch"):
        update(mine, upstream=str(upstream))
    other = create(tmp_path / "other", {"pyproject.toml": '[project]\nname = "other"\n'})
    with pytest.raises(ValueError, match="snapvault template"):
        update(other, upstream=str(upstream))


def test_untracked_file_in_the_way(upstream, mine):
    (mine / "snapvault/added.py").write_text("untracked\n")
    with pytest.raises(ValueError, match="in the way: snapvault/added.py"):
        update(mine, apply_changes=True, upstream=str(upstream))
    assert (mine / "snapvault/added.py").read_text() == "untracked\n"
    assert (mine / "snapvault/core.py").read_text() == "old\n"


def test_symlinked_folder_is_refused(upstream, mine, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    git(mine, "rm", "-rq", "docs")
    os.symlink(outside, mine / "snapvault/linked")
    commit(mine)
    write(upstream, {"snapvault/linked/file.py": "x\n"})
    release(upstream, "0.3.0")
    with pytest.raises(ValueError, match="Symbolic links"):
        update(mine, apply_changes=True, upstream=str(upstream))
    assert list(outside.iterdir()) == []


def refused(upstream, mine, match, **options):
    """The update must fail and leave the commit, the index and the files alone."""
    before, head = git(mine, "status", "--porcelain", "--ignored"), git(mine, "rev-parse", "HEAD")
    with pytest.raises(ValueError, match=match):
        update(mine, apply_changes=True, upstream=str(upstream), **options)
    assert git(mine, "rev-parse", "HEAD") == head
    assert git(mine, "status", "--porcelain", "--ignored") == before


def test_failure_changes_nothing(upstream, mine, monkeypatch):
    real = updater.git

    def fail(folder, *args, **options):
        if "merge" in args:
            raise ValueError("git merge failed")
        return real(folder, *args, **options)

    monkeypatch.setattr(updater, "git", fail)
    before = files(mine)
    refused(upstream, mine, "git merge failed")
    assert files(mine) == before


def test_hooks_cannot_add_or_delete_user_files(upstream, mine):
    write(mine, {"notes/draft.md": "not in git yet\n"})
    for name in ("pre-commit", "post-merge", "post-checkout"):
        hook = mine / ".git/hooks" / name
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\ngit add -A\nexit 1\n")
        hook.chmod(0o755)
    assert update(mine, apply_changes=True, upstream=str(upstream)) == 0
    assert (mine / "notes/draft.md").read_text() == "not in git yet\n"
    assert git(mine, "status", "--porcelain", "-uall") == "?? notes/draft.md"
    assert "draft" not in git(mine, "show", "--stat", "HEAD")


@pytest.mark.parametrize("flag", ["--assume-unchanged", "--skip-worktree"])
def test_changes_hidden_from_git_are_not_lost(upstream, mine, flag):
    git(mine, "update-index", flag, "snapvault/core.py")
    (mine / "snapvault/core.py").write_text("hidden edit\n")
    refused(upstream, mine, "undo that first: snapvault/core.py")
    assert (mine / "snapvault/core.py").read_text() == "hidden edit\n"


def test_ignored_files_in_the_way_are_not_lost(upstream, mine):
    write(upstream, {"snapvault/more/file.py": "x\n"})
    release(upstream, "0.3.0")
    write(mine, {".gitignore": "snapvault/more\n"})
    commit(mine)
    (mine / "snapvault/more").write_text("ignored\n")
    refused(upstream, mine, "in the way: snapvault/more")
    assert (mine / "snapvault/more").read_text() == "ignored\n"


def test_going_back_to_an_older_version_is_an_edit(upstream, mine, capsys):
    assert update(mine, apply_changes=True, upstream=str(upstream)) == 0
    write(mine, {"snapvault/core.py": "old\n", "README.md": "old readme\n"})
    commit(mine)
    write(upstream, {"snapvault/core.py": "newer\n", "README.md": "newer readme\n"})
    release(upstream, "0.3.0")
    capsys.readouterr()
    assert update(mine, apply_changes=True, upstream=str(upstream)) == 1
    assert "! snapvault/core.py" in capsys.readouterr().out
    assert update(mine, apply_changes=True, overwrite=True, upstream=str(upstream)) == 0
    assert (mine / "snapvault/core.py").read_text() == "newer\n"
    assert (mine / "README.md").read_text() == "old readme\n"


def test_removed_processor_file_is_not_restored_silently(upstream, mine, capsys):
    git(mine, "rm", "-q", "snapvault/core.py", ".github/workflows/process.yml")
    commit(mine)
    assert update(mine, apply_changes=True, upstream=str(upstream)) == 1
    assert "! snapvault/core.py" in capsys.readouterr().out
    assert update(mine, apply_changes=True, overwrite=True, upstream=str(upstream)) == 0
    assert (mine / "snapvault/core.py").read_text() == "new\n"
    assert not (mine / ".github/workflows/process.yml").exists()  # The release did not change it.


def test_file_modes_are_compared(upstream, mine):
    git(upstream, "update-index", "--chmod=+x", "docs/guide.md", "snapvault/core.py")
    git(upstream, "commit", "-q", "-m", "modes")
    git(upstream, "reset", "-q", "--hard")
    release(upstream, "0.3.0")
    (mine / "README.md").chmod(0o755)
    commit(mine)
    assert update(mine, apply_changes=True, upstream=str(upstream)) == 0
    assert git(mine, "ls-files", "-s", "docs/guide.md").startswith("100755")
    assert git(mine, "ls-files", "-s", "README.md").startswith("100755")
    assert (mine / "README.md").read_text() == "old readme\n"


def test_repository_made_just_before_a_release(tmp_path, upstream):
    """The version is raised before the tag exists, so the files match no release exactly."""
    write(upstream, {"pyproject.toml": NEW["pyproject.toml"].replace("0.2.0", "0.3.0")})
    commit(upstream)
    copy = create(tmp_path / "copy", files(upstream))
    write(upstream, {"snapvault/core.py": "last fix\n", "README.md": "last fix\n"})
    commit(upstream)
    git(upstream, "tag", "v0.3.0")
    assert update(copy, apply_changes=True, upstream=str(upstream)) == 0
    assert (copy / "snapvault/core.py").read_text() == "last fix\n"
    assert (copy / "README.md").read_text() == "last fix\n"


def test_file_added_between_releases_and_removed_stays_removed(tmp_path, upstream):
    write(upstream, {"docs/more.md": "more\n"})
    commit(upstream)
    copy = create(tmp_path / "copy", files(upstream))
    git(copy, "rm", "-q", "docs/more.md")
    commit(copy)
    release(upstream, "0.3.0")
    assert update(copy, apply_changes=True, upstream=str(upstream)) == 0
    assert not (copy / "docs/more.md").exists()


def test_update_again_after_reverting_it(upstream, mine):
    assert update(mine, apply_changes=True, upstream=str(upstream)) == 0
    git(mine, "revert", "--no-edit", "HEAD")
    assert update(mine, apply_changes=True, upstream=str(upstream)) == 0
    assert (mine / "snapvault/added.py").read_text() == "added\n"
    assert (mine / "snapvault/core.py").read_text() == "new\n"


def test_commit_made_during_the_update_is_kept(upstream, mine, monkeypatch):
    real = updater.apply

    def late(root, *args):
        write(mine, {"snapvault/core.py": "just committed\n"})
        commit(mine)
        real(root, *args)

    monkeypatch.setattr(updater, "apply", late)
    with pytest.raises(ValueError, match="git"):
        update(mine, apply_changes=True, upstream=str(upstream))
    assert git(mine, "show", "HEAD:snapvault/core.py") == "just committed"
    assert (mine / "snapvault/core.py").read_text() == "just committed\n"
    assert git(mine, "status", "--porcelain") == ""


def test_interrupted_update_says_how_to_finish(upstream, mine):
    write(mine, {".gitattributes": "snapvault/core.py filter=broken\n"})
    commit(mine)
    git(mine, "config", "filter.broken.clean", "cat")
    git(mine, "config", "filter.broken.smudge", "false")
    git(mine, "config", "filter.broken.required", "true")
    with pytest.raises(ValueError, match="git reset --hard") as error:
        update(mine, apply_changes=True, upstream=str(upstream))
    git(mine, "config", "--unset", "filter.broken.required")
    git(mine, *str(error.value).splitlines()[-1].split()[1:])
    assert (mine / "snapvault/core.py").read_text() == "new\n"
    assert (mine / "notes/a.md").read_text() == "my note\n"
    assert git(mine, "status", "--porcelain") == ""


def test_inherited_git_variables_are_ignored(upstream, mine, tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "nowhere"))
    monkeypatch.setenv("GIT_INDEX_FILE", str(tmp_path / "other-index"))
    assert update(mine, apply_changes=True, upstream=str(upstream)) == 0
    monkeypatch.undo()
    assert git(mine, "status", "--porcelain") == ""


def test_release_must_contain_its_own_version(upstream, mine):
    git(upstream, "tag", "v0.9.0")
    refused(upstream, mine, "v0.9.0 does not contain the version")


def test_strict_bare_repository_setting(upstream, mine, tmp_path, monkeypatch):
    config = tmp_path / "gitconfig"
    config.write_text("[safe]\n\tbareRepository = explicit\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    assert update(mine, apply_changes=True, upstream=str(upstream)) == 0


def test_unknown_old_release_does_not_guess():
    plan = make_plan(
        {"snapvault/core.py": "a", "README.md": "mine"}, None,
        {"snapvault/core.py": "b", "snapvault/new.py": "c", "README.md": "d", "docs/x.md": "e",
         "snapvault.yml": "f"},
        {"snapvault/core.py": {"a", "b"}, "README.md": {"d"}}, ("inbox",),
    )
    assert plan.changed == {"snapvault/core.py": "b"}
    assert plan.added == {"snapvault/new.py": "c"}
    assert plan.kept == ["README.md"]
    assert plan.review == ["snapvault.yml"]


def test_command_line_error_is_one_line(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["snapvault", "update", "--repo-root", str(tmp_path)])
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    assert main() == 1
    output = capsys.readouterr().out
    assert output.startswith("Could not update: git rev-parse failed")
    assert output.count("\n") == 1
