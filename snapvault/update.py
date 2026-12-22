"""Move a repository created from the template to a snapvault release.

The repository shares no history with this one, so every file is compared by its Git blob and mode.
A file was not edited by the user when it matches the release the repository is on, or a version
published after it (the template can be copied between two releases), or when it never changed since
the repository was created and was published at any time.
"""

import os
import re
import subprocess
import tempfile
import tomllib
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from snapvault.processor import inside, load_config, log_text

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
# Set by Git while it runs a hook or an alias. They would point these commands at other places.
GIT_PLACES = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_PREFIX",
              "GIT_NAMESPACE", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES")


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


def git(folder, *args, data=None, env=None):
    """Run git without prompts and return its output, or raise ValueError with git's message."""
    inherited = {name: value for name, value in os.environ.items() if name not in GIT_PLACES}
    try:
        result = subprocess.run(
            # The downloaded release is a bare repository, which some Git settings refuse.
            ["git", "-c", "safe.bareRepository=all", *args], cwd=folder, input=data,
            capture_output=True, check=False, timeout=TIMEOUT,
            env={**inherited, "GIT_TERMINAL_PROMPT": "0", **(env or {})},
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


def published_files(folder, revision):
    """Return {path: {(mode, blob), ...}} for every version of every file in a revision range."""
    output = git(folder, "-c", "log.showRoot=true", "log", "-m", "--raw", "--no-abbrev",
                 "--no-renames", "-z", "--format=", revision)
    files = {}
    tokens = iter(output.split(b"\0"))
    for token in tokens:
        details = token.strip()
        if details.startswith(b":"):
            _, mode, _, blob, _ = details.decode().split()
            files.setdefault(os.fsdecode(next(tokens)), set()).add((mode, blob))
    return files


def under(path, roots):
    return any(path == root or path.startswith(root + "/") for root in roots)


def folder_removed(path, mine, base):
    """Whether the user deleted a whole folder of the old release that would hold this file."""
    folders = [str(parent) + "/" for parent in PurePosixPath(path).parents if parent.name]
    return any(any(name.startswith(folder) for name in base)
               and not any(name.startswith(folder) for name in mine) for folder in folders)


def untouched_files(root, head, source, revision):
    """Return the files the repository was created with, and those of them that never changed
    since and were published upstream at any time."""
    first = git(root, "rev-list", "--max-parents=0", head).decode().split()[-1]
    created = tree(root, first)
    mine, published = published_files(root, head), published_files(source, revision)
    return created, {path for path, entry in created.items()
                     if mine.get(path) == {entry} and entry in published.get(path, ())}


def make_plan(mine, base, target, published, user_data, overwrite=False, created=(), untouched=()):
    """Decide what happens to each file.

    mine, base and target map paths to (mode, blob) in the user's repository, in the release it
    was on (None when that is unknown) and in the new release. published holds the versions that
    came after base. created and untouched are the results of untouched_files.
    """
    plan = Plan()
    before = base or {}
    for path in sorted(target.keys() | before.keys() | published.keys()):
        have, old, new = mine.get(path), before.get(path), target.get(path)
        if have == new or under(path, user_data):
            continue
        core = under(path, CORE)
        if under(path, USER_EDITED):
            if base is None or old != new:
                plan.review.append(path)
        elif have is None and old is None and path not in created:
            if core or (base is not None and not folder_removed(path, mine, base)):
                plan.added[path] = new
        elif have is None and not core:
            continue  # The user removed it.
        elif have is None or not (have == old or have in published.get(path, ())
                                  or path in untouched):
            if new is None and old is None:
                continue  # The user's own file under a name that was once used upstream.
            if not core or old == new:
                plan.kept.append(path)
            elif not overwrite:
                plan.blocked.append(path)
            elif new is None:
                plan.removed.append(path)
            else:
                (plan.added if have is None else plan.changed)[path] = new
        elif new is None:
            plan.removed.append(path)
        else:
            plan.changed[path] = new
    return plan


def project_version(folder, revision="HEAD"):
    try:
        project = tomllib.loads(git(folder, "show", f"{revision}:pyproject.toml").decode())["project"]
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


def apply(root, head, source, plan, target, message):
    """Commit the planned files.

    The commit is built next to the working folder. Git then moves the branch to it, and refuses
    to do so when that would overwrite something that is not committed.
    """
    for path in plan.paths:
        inside(root, path)
    for path in plan.added:
        # Checked here because Git may replace files that .gitignore covers.
        for place in (path, *map(str, PurePosixPath(path).parents)):
            if os.path.lexists(root / place) and (place == path or not (root / place).is_dir()):
                raise ValueError(f"An untracked file is in the way: {place}")
    planned = set(plan.paths)
    for entry in git(root, "ls-files", "-v", "-z").split(b"\0"):
        flag, path = entry[:1], os.fsdecode(entry[2:])
        if path in planned and flag != b"H":
            raise ValueError("Git was told to ignore changes to this file (assume-unchanged, "
                             f"skip-worktree or sparse checkout), so undo that first: {path}")

    entries = []
    for path in plan.paths:
        mode, blob = target.get(path, ("0", "0" * len(head)))
        if path in target:
            content = git(source, "cat-file", "blob", blob)
            blob = git(root, "hash-object", "-w", "--stdin", data=content).decode().strip()
        entries.append(f"{mode} {blob}\t".encode() + os.fsencode(path) + b"\0")
    index = {"GIT_INDEX_FILE": str(source.parent / "index")}
    git(root, "read-tree", head, env=index)
    git(root, "update-index", "-z", "--index-info", data=b"".join(entries), env=index)
    files = git(root, "write-tree", env=index).decode().strip()
    commit = git(root, "commit-tree", files, "-p", head, "-m", message).decode().strip()
    # Hooks are off: one that stages or rewrites files could put user data in this commit.
    try:
        git(root, "-c", f"core.hooksPath={os.devnull}", "-c", "merge.verifySignatures=false",
            "merge", "-q", "--ff-only", "--no-squash", "--no-autostash", "--no-overwrite-ignore",
            commit)
    except ValueError as error:
        try:
            unchanged = not git(root, "status", "--porcelain", "--untracked-files=no").strip()
        except ValueError:
            unchanged = False  # The same problem can stop this command too.
        if unchanged:
            raise
        raise ValueError(f"{error}\nThe update stopped halfway. Everything you committed is safe. "
                         "Solve the problem above, then finish\nthe update with the command below. "
                         "It discards changes to these files that you did not commit.\n"
                         f"git reset --hard {commit}") from None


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
        if project_version(source, f"refs/tags/{tag}") != version:
            raise ValueError(f"{tag} does not contain the version it is named after")
        try:
            base = tree(source, f"refs/tags/{tag_name(current)}")
            history = f"refs/tags/{tag_name(current)}..refs/tags/{tag}"
        except ValueError:
            base, history = None, f"refs/tags/{tag}"
        head = git(root, "rev-parse", "HEAD").decode().strip()
        created, untouched = untouched_files(root, head, source, f"refs/tags/{tag}")
        plan = make_plan(tree(root, head), base, target, published_files(source, history),
                         user_data, overwrite, created, untouched)

        print(f"This repository: {tag_name(current)}. Release: {tag}.")
        show("Will be added:", plan.added, "+")
        show("Will be updated:", plan.changed, "~")
        show("Will be removed:", plan.removed, "-")
        show("You edited or removed these, so they stay as they are:", plan.kept)
        show(f"Your settings and templates stay as they are. {tag} changes these; compare them at\n"
             f"{UPSTREAM}/tree/{tag}", plan.review)
        if plan.blocked:
            show(f"You edited or removed these processor files, and {tag} changes them too:", plan.blocked, "!")
            print("\nNothing was changed. Move your edits elsewhere, or add --overwrite to replace "
                  "these files\nwith the release. Your version stays in the Git history.")
            return 1
        if not plan.paths:
            print("\nNothing to update.")
            return 0
        if not apply_changes:
            print("\nNothing was changed yet. Run the command again with --apply to update.")
            return 0
        apply(root, head, source, plan, target, f"Update snapvault to {tag}")
    print("\nUpdated in one new commit. Check it with `git show --stat`, then run `git push`.")
    if any(under(path, (".github/workflows",)) for path in plan.paths):
        print("It changes a workflow file. If GitHub rejects the push, your Git credentials need "
              "the `workflow` permission.")
    return 0
