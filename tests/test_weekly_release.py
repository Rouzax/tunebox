"""scripts/weekly_release.sh against a real git repository and a stand-in docker."""

import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / "scripts" / "weekly_release.sh"
IMAGE = "ghcr.io/rouzax/tunebox"
BUILT = "sha256:" + "b" * 64
OTHER = "sha256:" + "c" * 64

# Each image is a file of packages, each published tag a file with its digest.
DOCKER = """#!/bin/sh
name() { echo "${1#ghcr.io/rouzax/tunebox}" | tr -d ':@'; }
case "$1" in
run) cat "$FAKE/packages-$(name "$5")" ;;
buildx)
    [ ! -e "$FAKE/down" ] || { echo "ERROR: connection refused" >&2; exit 1; }
    cat "$FAKE/tag-$(name "$4")" 2>/dev/null || { echo "ERROR: $4: not found" >&2; exit 1; } ;;
esac
"""


class Setup:
    def __init__(self, folder: Path) -> None:
        self.repo, self.fake = folder / "repo", folder / "fake"
        self.repo.mkdir()
        self.fake.mkdir()
        docker = self.fake / "docker"
        docker.write_text(DOCKER)
        docker.chmod(0o755)
        self.git("init", "-q")
        self.commit("tunebox/app.py")
        self.git("tag", "v1.1.0")
        self.packages("1.1.0", "busybox-1.37.0-r34", "apk-tools-3.0.12-r0")
        self.packages(BUILT, "apk-tools-3.0.12-r0", "busybox-1.37.0-r34")

    def git(self, *args: str) -> None:
        who = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid"]
        subprocess.run(["git", *who, *args], cwd=self.repo, check=True, capture_output=True)

    def commit(self, name: str) -> None:
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{path.exists()}")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", name)

    def packages(self, image: str, *names: str) -> None:
        path = self.fake / f"packages-{image.replace(':', '')}"
        path.write_text("".join(f"{name}\n" for name in names))

    def published(self, version: str, digest: str) -> None:
        (self.fake / f"tag-{version}").write_text(f"{digest}\n")

    def run(self) -> tuple[int, dict[str, str], str]:
        output, notes = self.fake / "output", self.fake / "notes"
        env = {
            **os.environ,
            "PATH": f"{self.fake}:{os.environ['PATH']}",
            "FAKE": str(self.fake),
            "DIGEST": BUILT,
            "GITHUB_OUTPUT": str(output),
        }
        done = subprocess.run(
            [SCRIPT, notes], cwd=self.repo, env=env, check=False, capture_output=True
        )
        lines = output.read_text().splitlines() if output.exists() else []
        return (
            done.returncode,
            dict(line.split("=", 1) for line in lines),
            notes.read_text() if notes.exists() else "",
        )


@pytest.fixture
def setup(tmp_path: Path) -> Setup:
    return Setup(tmp_path)


def test_a_week_without_changes_makes_no_release(setup: Setup) -> None:
    assert setup.run() == (0, {}, "")


@pytest.mark.parametrize("name", ["README.md", "web/tests/a.test.js", "web/package.json"])
def test_files_outside_the_image_make_no_release(setup: Setup, name: str) -> None:
    setup.commit(name)
    assert setup.run() == (0, {}, "")


def test_a_change_of_tunebox_makes_the_next_patch_release(setup: Setup) -> None:
    setup.commit("web/index.html")
    assert setup.run() == (0, {"version": "1.1.1", "series": "1.1"}, "")


def test_updated_packages_make_a_release_that_names_them(setup: Setup) -> None:
    setup.packages(BUILT, "busybox-1.37.0-r35", "apk-tools-3.0.12-r0", "new-lib-2.0-r1")
    code, output, notes = setup.run()
    assert (code, output) == (0, {"version": "1.1.1", "series": "1.1"})
    assert notes.splitlines()[0] == "## Updated system packages"
    assert "- busybox 1.37.0-r35 (was 1.37.0-r34)" in notes
    assert "- new-lib 2.0-r1 (new)" in notes
    assert "apk-tools" not in notes


def test_a_published_version_is_never_used_for_another_image(setup: Setup) -> None:
    # A run that stopped between the image tag and the release left 1.1.1.
    setup.commit("tunebox/app.py")
    setup.published("1.1.1", OTHER)
    assert setup.run()[1]["version"] == "1.1.2"


def test_a_repeated_run_finishes_its_own_version(setup: Setup) -> None:
    setup.commit("tunebox/app.py")
    setup.published("1.1.1", BUILT)
    assert setup.run()[1]["version"] == "1.1.1"


def test_a_registry_that_does_not_answer_stops_the_release(setup: Setup) -> None:
    setup.commit("tunebox/app.py")
    (setup.fake / "down").touch()
    code, output, _ = setup.run()
    assert code != 0 and output == {}


def test_unreadable_packages_stop_the_release(setup: Setup) -> None:
    (setup.fake / "packages-1.1.0").unlink()
    code, output, _ = setup.run()
    assert code != 0 and output == {}
