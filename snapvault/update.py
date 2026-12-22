"""Move a repository created from the template to a snapvault release.

The repository shares no history with this one, so every file is compared by its Git blob: a file
that matches any version published upstream was not edited by the user and can be replaced.
"""

import os
import re
import subprocess
import tempfile
import tomllib
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from snapvault.processor import _atomic, inside, load_config, log_text

UPSTREAM = "https://github.com/bilalfarukozdemir/snapvault"
VERSION = re.compile(r"v?(\d+)\.(\d+)\.(\d+)")
# The user's content. Never read, written or listed.
USER_DATA = ("inbox", "processed", ".snapvault")
# Files the user is expected to edit. Changes are reported and left to the user.
USER_EDITED = ("snapvault.yml", "templates")
# The processor only works as a whole, so these are updated together or not at all.
CORE = ("snapvault", "spec", "pyproject.toml", ".github/constraints.txt",
        ".github/workflows/process.yml")
TIMEOUT = 300


@dataclass
class Plan:
    added: dict = field(default_factory=dict)
    changed: dict = field(default_factory=dict)
    removed: list = field(default_factory=list)
    review: list = field(default_factory=list)
    kept: list = field(default_factory=list)
    blocked: list = field(default_factory=list)

    @property
    def paths(self):
        return sorted([*self.added, *self.changed, *self.removed])


def git(folder, *args, data=None):
    """Run git without prompts and return its output, or raise ValueError with git's message."""
    try:
        result = subprocess.run(
            ["git", *args], cwd=folder, input=data, capture_output=True, check=False,
            timeout=TIMEOUT, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
    except FileNotFoundError:
        raise ValueError("git is not installed") from None
    except subprocess.TimeoutExpired:
        raise ValueError(f"git {args[0]} took too long") from None
    if result.returncode:
        message = os.fsdecode(result.stderr).strip() or f"exit code {result.returncode}"
        raise ValueError(f"git {args[0]} failed: {message}")
    return result.stdout


def parse_version(text):
    match = VERSION.fullmatch(text.strip())
    if not match:
        raise ValueError(f"Not a release version: {text}")
    return tuple(map(int, match.groups()))


def tag_name(version):
    return "v" + ".".join(map(str, version))


def latest_release(upstream):
    versions = []
    for line in os.fsdecode(git(None, "ls-remote", "--tags", "--refs", upstream)).splitlines():
        name = line.rpartition("refs/tags/")[2]
        if name.startswith("v") and VERSION.fullmatch(name):
            versions.append(parse_version(name))
    if not versions:
        raise ValueError("No snapvault release was found")
    return max(versions)


def tree(folder, revision):
    """Return {path: (mode, blob)} for every file in a revision."""
    files = {}
    for entry in git(folder, "ls-tree", "-r", "-z", "--full-tree", revision).split(b"\0"):
        if entry:
            details, _, path = entry.partition(b"\t")
            mode, _, blob = details.decode().split()
            files[os.fsdecode(path)] = (mode, blob)
    return files


def published_blobs(folder, revision):
    """Return {path: {blob, ...}} for every version of every file up to a revision."""
    output = git(folder, "-c", "log.showRoot=true", "log", "-m", "--raw", "--no-abbrev",
                 "--no-renames", "-z", "--format=", revision)
    blobs = {}
    tokens = iter(output.split(b"\0"))
    for token in tokens:
        details = token.strip()
        if details.startswith(b":"):
            blob = details.split()[3].decode()
            blobs.setdefault(os.fsdecode(next(tokens)), set()).add(blob)
    return blobs


def under(path, roots):
    return any(path == root or path.startswith(root + "/") for root in roots)


def folder_removed(path, mine, base):
    """Whether the user deleted a whole folder of the old release that would hold this file."""
    folders = [str(parent) + "/" for parent in PurePosixPath(path).parents if parent.name]
    return any(any(name.startswith(folder) for name in base)
               and not any(name.startswith(folder) for name in mine) for folder in folders)


def make_plan(mine, base, target, published, user_data, overwrite=False):
    """Decide what happens to each file.

    mine, base and target map paths to blobs in the user's repository, in the release it was on
    (None when that is unknown) and in the new release.
    """
    plan = Plan()
    before = base or {}
    for path in sorted(target.keys() | published.keys()):
        have, old, new = mine.get(path), before.get(path), target.get(path)
        if have == new or under(path, user_data):
            continue
        core = under(path, CORE)
        if under(path, USER_EDITED):
            if base is None or old != new:
                plan.review.append(path)
        elif have is None:
            # A missing file outside the processor was removed on purpose, unless it is new.
            if core or (base is not None and old is None
                        and not folder_removed(path, mine, base)):
                plan.added[path] = new
        elif have not in published.get(path, ()):
            if new is None and old is None:
                continue  # The user's own file under a name that was once used upstream.
            if not core or old == new:
                plan.kept.append(path)
            elif not overwrite:
                plan.blocked.append(path)
            elif new is None:
                plan.removed.append(path)
            else:
                plan.changed[path] = new
        elif new is None:
            plan.removed.append(path)
        else:
            plan.changed[path] = new
    return plan


def project_version(folder):
    try:
        project = tomllib.loads(git(folder, "show", "HEAD:pyproject.toml").decode())["project"]
        if project["name"] != "snapvault":
            raise ValueError
        return parse_version(project["version"])
    except (ValueError, KeyError, TypeError):
        raise ValueError("This is not a repository created from the snapvault template") from None


def check_repository(root):
    if git(root, "rev-parse", "--show-prefix").strip():
        raise ValueError("Run this from the top folder of your repository")
    try:
        git(root, "symbolic-ref", "-q", "HEAD")
    except ValueError:
        raise ValueError("Check out a branch first") from None
    if git(root, "status", "--porcelain", "--untracked-files=no").strip():
        raise ValueError("Commit or discard your local changes first")


def apply(root, source, plan, modes, message):
    """Write the planned files and commit them, or leave the repository as it was."""
    targets = {path: inside(root, path) for path in plan.paths}
    for path in plan.added:
        if os.path.lexists(targets[path]):
            raise ValueError(f"An untracked file is in the way: {path}")
    contents = {path: git(source, "cat-file", "blob", blob)
                for path, blob in {**plan.added, **plan.changed}.items()}
    try:
        for path, content in contents.items():
            targets[path].parent.mkdir(parents=True, exist_ok=True)
            _atomic(targets[path], root, lambda stream, content=content: stream.write(content))
            if modes[path] == "100755":
                targets[path].chmod(0o755)
        for path in plan.removed:
            targets[path].unlink()
        names = b"".join(os.fsencode(path) + b"\0" for path in plan.paths)
        git(root, "--literal-pathspecs", "add", "-A", "-f", "--pathspec-from-file=-",
            "--pathspec-file-nul", data=names)
        git(root, "commit", "-q", "-m", message)
    except BaseException:
        for path in plan.added:
            targets[path].unlink(missing_ok=True)
        git(root, "reset", "-q", "--hard", "HEAD")
        raise


def show(title, paths, mark=" "):
    if paths:
        print(f"\n{title}")
        for path in paths:
            print(f"  {mark} {log_text(path)}")


def update(root, to=None, apply_changes=False, overwrite=False, upstream=UPSTREAM):
    root = Path(root).resolve()
    check_repository(root)
    current = project_version(root)
    version = parse_version(to) if to else latest_release(upstream)
    if version < current:
        raise ValueError(f"This repository is on {tag_name(current)}, which is newer than "
                         f"{tag_name(version)}. To go back, revert the update commit")
    tag = tag_name(version)
    config = load_config(root)
    user_data = (*USER_DATA, Path(config["notes_dir"]).as_posix(),
                 Path(config["attachments_dir"]).as_posix())

    with tempfile.TemporaryDirectory(prefix="snapvault-update-") as folder:
        source = Path(folder) / "release.git"
        git(None, "clone", "-q", "--bare", "--branch", tag, "--", upstream, str(source))
        target = tree(source, f"refs/tags/{tag}")
        if any(mode not in {"100644", "100755"} for mode, _ in target.values()):
            raise ValueError(f"{tag} contains files that cannot be copied")
        try:
            base = tree(source, f"refs/tags/{tag_name(current)}")
        except ValueError:
            base = None

        def blobs(files):
            return None if files is None else {path: blob for path, (_, blob) in files.items()}

        plan = make_plan(blobs(tree(root, "HEAD")), blobs(base), blobs(target),
                         published_blobs(source, f"refs/tags/{tag}"), user_data, overwrite)

        print(f"This repository: {tag_name(current)}. Release: {tag}.")
        show("Will be added:", plan.added, "+")
        show("Will be updated:", plan.changed, "~")
        show("Will be removed:", plan.removed, "-")
        show("You edited these, so they stay as they are:", plan.kept)
        show(f"Your settings and templates stay as they are. {tag} changes these; compare them at\n"
             f"{UPSTREAM}/tree/{tag}", plan.review)
        if plan.blocked:
            show(f"You edited these processor files, and {tag} changes them too:", plan.blocked, "!")
            print("\nNothing was changed. Move your edits elsewhere, or add --overwrite to replace "
                  "these files\nwith the release. Your version stays in the Git history.")
            return 1
        if not plan.paths:
            print("\nNothing to update.")
            return 0
        if not apply_changes:
            print("\nNothing was changed yet. Run the command again with --apply to update.")
            return 0
        apply(root, source, plan, {path: mode for path, (mode, _) in target.items()},
              f"Update snapvault to {tag}")
    print("\nUpdated in one new commit. Check it with `git show --stat`, then run `git push`.")
    if any(under(path, (".github/workflows",)) for path in plan.paths):
        print("It changes a workflow file. If GitHub rejects the push, your Git credentials need "
              "the `workflow` permission.")
    return 0
