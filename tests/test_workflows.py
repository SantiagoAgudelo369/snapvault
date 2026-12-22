import re
import tomllib
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = sorted((ROOT / ".github/workflows").glob("*.yml"))


def pinned_versions():
    pins = {}
    for line in (ROOT / ".github/constraints.txt").read_text().splitlines():
        line = line.split("#")[0].strip()
        if line:
            name, _, version = line.partition("==")
            assert version, f"constraint is not an exact pin: {line}"
            pins[re.sub(r"[-_.]+", "-", name).lower()] = version
    return pins


def test_actions_are_pinned_to_commit_shas():
    assert WORKFLOWS
    for workflow in WORKFLOWS:
        uses = re.findall(r"^\s*-?\s*uses:\s*(\S+)(.*)$", workflow.read_text(), re.MULTILINE)
        assert uses, workflow.name
        for reference, rest in uses:
            assert re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", reference), reference
            assert re.fullmatch(r"\s+# v\d+(\.\d+)*\s*", rest), f"missing version comment: {reference}"


def test_workflows_install_with_constraints():
    for workflow in WORKFLOWS:
        installs = re.findall(r"pip install .*", workflow.read_text())
        assert installs, workflow.name
        assert all("-c .github/constraints.txt" in line for line in installs), workflow.name


def test_every_declared_dependency_is_pinned():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    declared = project["dependencies"] + project["optional-dependencies"]["dev"]
    pins = pinned_versions()
    for requirement in declared:
        name = re.match(r"[A-Za-z0-9_.-]+", requirement)[0]
        assert re.sub(r"[-_.]+", "-", name).lower() in pins, name


def test_build_dependencies_are_exactly_pinned():
    build = tomllib.loads((ROOT / "pyproject.toml").read_text())["build-system"]
    assert all(re.fullmatch(r"[\w-]+==[\d.]+", requirement) for requirement in build["requires"])


def test_captures_do_not_run_the_test_suite():
    # YAML 1.1 reads the key "on" as true.
    push = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())[True]["push"]
    assert "inbox/**" in push["paths-ignore"]
