#!/usr/bin/env bash
# Decides whether the weekly build is a release, and under which version.
#
# Usage: DIGEST=sha256:... scripts/weekly_release.sh NOTES
#
# Run in a checkout with tags. It is a patch release when what goes into the
# image (the .dockerignore allowlist) or an Alpine package in it changed since
# the last release tag. It then writes version and series to $GITHUB_OUTPUT,
# and the updated packages to the file NOTES; otherwise it writes nothing.
set -euo pipefail

notes=$1
image=ghcr.io/rouzax/tunebox

packages() {
    docker run --rm --entrypoint apk "$1" info -v | LC_ALL=C sort
}

# The digest behind an image tag; empty when the tag does not exist. Any other
# error ends the run: an unknown answer must not read as a free version.
published() {
    local answer
    if answer=$(docker buildx imagetools inspect "$1" --format '{{.Manifest.Digest}}' 2>&1); then
        echo "$answer"
    elif [[ $answer != *"not found"* ]]; then
        echo "$answer" >&2
        return 1
    fi
}

last=$(git describe --tags --abbrev=0 --match 'v*.*.*' HEAD)
IFS=. read -r major minor patch <<< "${last#v}"
before=$(packages "$image:${last#v}")
now=$(packages "$image@${DIGEST:?}")

if [[ $before == "$now" ]] && git diff --quiet "$last" HEAD -- \
    tunebox web web_admin tunebox.example.toml Dockerfile \
    ':(exclude)web/tests' ':(exclude)web/package.json'; then
    echo "Nothing in the image changed since $last: no release."
    exit 0
fi

# A published version never changes. A run that stopped after the image tag
# and before the release leaves a version without a git tag: only a repeat
# with the same image may finish it.
while true; do
    patch=$((patch + 1))
    digest=$(published "$image:$major.$minor.$patch")
    [[ -n $digest && $digest != "$DIGEST" ]] || break
done

if [[ $before != "$now" ]]; then
    # Lines are name-version-release; the name may hold dashes itself.
    awk '
        match($0, /-[^-]+-r[0-9]+$/) {
            name = substr($0, 1, RSTART - 1); version = substr($0, RSTART + 1)
            if (NR == FNR) { old[name] = version; next }
            if (!(name in old)) print "- " name " " version " (new)"
            else if (old[name] != version) print "- " name " " version " (was " old[name] ")"
        }
        BEGIN { print "## Updated system packages\n" }
    ' <(echo "$before") <(echo "$now") > "$notes"
fi

{
    echo "version=$major.$minor.$patch"
    echo "series=$major.$minor"
} >> "$GITHUB_OUTPUT"
echo "Release $major.$minor.$patch, after $last."
