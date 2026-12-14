#!/bin/sh
# SPDX-License-Identifier: MIT WITH Plumlang-trademarks
#
# The whole road a package travels, offline: publish examples/hello-orchard
# into a fresh copy of the registry the way the publish workflow does
# (plum package, then tools/orchard.py add-version), check the index, then
# `plum add` it into a new project from that copy, through
# PLUM_ORCHARD=file://..., and run it. Also checks that the bundle in this
# repository is the one `plum package` makes from the example's source.
# Then the same for a package in a subdirectory of a repository that holds
# several, with the checks the workflow makes on the directory.
#
# Usage: sh tools/round-trip.sh /path/to/plum
set -u
PLUM=${1:?usage: sh tools/round-trip.sh /path/to/plum}
case $PLUM in
    /*) ;;
    *) PLUM=$(pwd)/$PLUM ;;
esac
root=$(cd "$(dirname "$0")/.." && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
fail() {
    echo "round trip: FAIL: $*"
    exit 1
}

PLUM_HOME="$tmp/home"
export PLUM_HOME NO_COLOR=1
# in a workflow, tools/orchard.py would write its answers there instead
unset GITHUB_OUTPUT ORCHARD_MESSAGE

# 1. Package the example, as the workflow does with a checked-out tag.
cp -R "$root/examples/hello-orchard" "$tmp/source"
(cd "$tmp/source" && "$PLUM" package --out "$tmp") >"$tmp/package.txt" 2>&1 ||
    { cat "$tmp/package.txt"; fail "plum package"; }
cat "$tmp/package.txt"
bundle="$tmp/hello-orchard-1.0.0.plumpkg"

# 2. The bundle committed here is that same bundle, byte for byte.
cmp -s "$bundle" "$root/packages/hello-orchard/1.0.0.plumpkg" ||
    fail "packages/hello-orchard/1.0.0.plumpkg isn't what plum package makes of examples/hello-orchard"

# 3. Publish it into an empty registry.
mkdir -p "$tmp/registry"
cp -R "$root/tools" "$tmp/registry/tools"
python3 "$tmp/registry/tools/orchard.py" add-version "$bundle" --package hello-orchard \
    --owner Circuit-Overtime --repository https://github.com/plumlang/registry || fail "add-version"
python3 "$tmp/registry/tools/orchard.py" validate || fail "validate"
# publishing the same version again is refused
python3 "$tmp/registry/tools/orchard.py" add-version "$bundle" --package hello-orchard \
    --owner Circuit-Overtime --repository https://github.com/plumlang/registry >/dev/null &&
    fail "the same version was published twice"
# and someone who doesn't own the name can't publish it
python3 "$tmp/registry/tools/orchard.py" add-version "$bundle" --package hello-orchard \
    --owner someone-else --repository https://github.com/plumlang/registry >/dev/null &&
    fail "a stranger published a version"

# the API docs, as the workflow makes them: from the unpacked bundle
python3 "$tmp/registry/tools/orchard.py" unpack "$bundle" "$tmp/doc-source" || fail "unpack"
cmp -s "$tmp/doc-source/plum.toml" "$root/examples/hello-orchard/plum.toml" || fail "unpack changed plum.toml"
if "$PLUM" doc "$tmp/doc-source" --format json --out - >"$tmp/doc.json" 2>"$tmp/doc.txt"; then
    python3 "$tmp/registry/tools/orchard.py" add-docs hello-orchard 1.0.0 "$tmp/doc.json" || fail "add-docs"
    python3 "$tmp/registry/tools/orchard.py" validate || fail "validate with docs"
    grep -q '"name": "greet"' "$tmp/registry/docs/hello-orchard/1.0.0.json" || fail "the docs have no greet"
    # docs of a version that isn't published are refused
    python3 "$tmp/registry/tools/orchard.py" add-docs hello-orchard 9.9.9 "$tmp/doc.json" >/dev/null &&
        fail "docs were recorded for a version that isn't published"
elif grep -q "unknown command 'doc'" "$tmp/doc.txt"; then
    echo "round trip: this plum has no plum doc (before 2.5.0): the docs aren't checked"
else
    cat "$tmp/doc.txt"
    fail "plum doc"
fi

# validate notices a bundle changed after it was published
published="$tmp/registry/packages/hello-orchard/1.0.0.plumpkg"
cp "$published" "$tmp/kept.plumpkg"
sed 's/from the orchard/from elsewhere/' "$tmp/kept.plumpkg" >"$published"
python3 "$tmp/registry/tools/orchard.py" validate >/dev/null && fail "validate missed a changed bundle"
cp "$tmp/kept.plumpkg" "$published"

# 4. Add it to a project, from that registry, and run it.
PLUM_ORCHARD="file://$tmp/registry"
export PLUM_ORCHARD
mkdir -p "$tmp/app"
cd "$tmp/app" || exit 1
printf '[package]\nname = "app"\nversion = "0.1.0"\nentry = "main.plum"\n' >plum.toml
printf 'seed hello_orchard\ndrop(hello_orchard.greet("Ada"))\ndrop(hello_orchard.cheer("Ada"))\n' >main.plum
"$PLUM" search greeting | grep -q '^hello-orchard 1.0.0' || fail "plum search"
"$PLUM" add hello-orchard || fail "plum add"
grep -q '^hello-orchard = "^1.0.0"$' plum.toml || fail "plum.toml has no dependency"
grep -q "^sha256 = \"$(sed -n 's/.*"sha256": "\([0-9a-f]*\)".*/\1/p' "$tmp/registry/index/he/hello-orchard.json")\"$" plum.lock ||
    fail "plum.lock doesn't have the published sha256"
out=$("$PLUM" run .) || fail "plum run"
[ "$out" = "$(printf 'Hello, Ada, from the orchard!\nHELLO, ADA, FROM THE ORCHARD!')" ] || fail "the program printed: $out"

# 5. A package in a subdirectory of a repository that holds several.
mono="$tmp/mono"
mkdir -p "$mono/two-words" "$mono/tools"
printf '[package]\nname = "two-words"\nversion = "0.2.0"\nentry = "lib.plum"\ndescription = "Joins two words"\nrepository = "https://github.com/plumlang/packages"\nkeywords = ["words"]\nplum = ">=2.3"\n' \
    >"$mono/two-words/plum.toml"
printf 'branch join(a: str, b: str) -> str => "{a} {b}"\n' >"$mono/two-words/lib.plum"
printf 'not a package\n' >"$mono/README.md"
orchard() { python3 "$tmp/registry/tools/orchard.py" "$@"; }
# the request names the directory; the form's earlier "Folder" is read too
for label in Directory Folder; do
    ISSUE_BODY=$(printf '### Package\n\ntwo-words\n\n### Repository\n\nhttps://github.com/plumlang/packages\n\n### Tag\n\ntwo-words-v0.2.0\n\n### %s\n\ntwo-words/\n' "$label") \
        orchard parse-issue publish >"$tmp/request.txt" || fail "parse-issue with a $label"
    grep -qx 'directory=two-words' "$tmp/request.txt" || fail "parse-issue: $(cat "$tmp/request.txt")"
done
ISSUE_BODY=$(printf '### Package\n\ntwo-words\n\n### Repository\n\nhttps://github.com/plumlang/packages\n\n### Tag\n\nv1\n\n### Directory\n\n_No response_\n') \
    orchard parse-issue publish | grep -qx 'directory=' || fail "parse-issue without a directory"
for bad in ../two-words /two-words 'two\words' .hidden/two-words two-words/../.. a//b; do
    ISSUE_BODY=$(printf '### Package\n\ntwo-words\n\n### Repository\n\nhttps://github.com/plumlang/packages\n\n### Tag\n\nv1\n\n### Directory\n\n%s\n' "$bad") \
        orchard parse-issue publish >/dev/null && fail "parse-issue took the directory $bad"
done
# the workflow's checks on the checkout
dir=$(orchard package-dir "$mono" two-words) || fail "package-dir"
[ "$dir" = "$(cd "$mono/two-words" && pwd -P)" ] || fail "package-dir printed $dir"
orchard package-dir "$mono" tools >/dev/null && fail "package-dir took a directory without plum.toml"
orchard package-dir "$mono" missing >/dev/null && fail "package-dir took a missing directory"
orchard package-dir "$mono" >/dev/null && fail "package-dir took a top without plum.toml"
ln -s "$tmp" "$mono/escape"
orchard package-dir "$mono" escape/mono/two-words >/dev/null && fail "package-dir went through a link"
rm "$mono/escape"
ln -s /etc/hostname "$mono/two-words/LICENSE"
orchard package-dir "$mono" two-words >/dev/null && fail "package-dir took a package with a link in it"
rm "$mono/two-words/LICENSE"
# package it there, as the workflow does, and publish it with its directory
(cd "$dir" && "$PLUM" package --out "$tmp") >"$tmp/package.txt" 2>&1 ||
    { cat "$tmp/package.txt"; fail "plum package in a subdirectory"; }
orchard add-version "$tmp/two-words-0.2.0.plumpkg" --package two-words --owner Circuit-Overtime \
    --repository https://github.com/plumlang/packages --tag two-words-v0.2.0 --directory two-words ||
    fail "add-version with a directory"
orchard validate || fail "validate with a directory"
python3 - "$tmp/registry" <<'PY' || fail "the index doesn't record the directory and the tag"
import json, sys
index = json.load(open(sys.argv[1] + "/index/tw/two-words.json"))
assert list(index)[3:5] == ["repository", "directory"] and index["directory"] == "two-words", index
assert index["versions"][-1]["tag"] == "two-words-v0.2.0", index
found = [p for p in json.load(open(sys.argv[1] + "/search.json"))["packages"] if p["name"] == "two-words"]
assert found and found[0]["directory"] == "two-words", found
PY
mkdir -p "$tmp/app3"
cd "$tmp/app3" || exit 1
printf '[package]\nname = "app3"\nversion = "0.1.0"\nentry = "main.plum"\n' >plum.toml
printf 'seed two_words\ndrop(two_words.join("plain", "plum"))\n' >main.plum
"$PLUM" add two-words || fail "plum add two-words"
out=$("$PLUM" run .) || fail "plum run with two-words"
[ "$out" = "plain plum" ] || fail "the program printed: $out"

# 6. Yanking keeps locked installs working and stops new resolutions.
cd "$tmp/registry" || exit 1
python3 tools/orchard.py yank hello-orchard 1.0.0 --owner Circuit-Overtime || fail "yank"
python3 tools/orchard.py validate || fail "validate after the yank"
cd "$tmp/app" || exit 1
rm -rf "$PLUM_HOME"
"$PLUM" install || fail "a yanked version from plum.lock"
mkdir -p "$tmp/app2"
cd "$tmp/app2" || exit 1
printf '[package]\nname = "app2"\nversion = "0.1.0"\nentry = "main.plum"\n' >plum.toml
"$PLUM" add hello-orchard 2>"$tmp/err" && fail "a yanked version was resolved"
grep -q "yanked" "$tmp/err" || fail "the error doesn't say the version was yanked"

echo "round trip: published, validated, added, run and yanked hello-orchard 1.0.0;"
echo "published two-words 0.2.0 from a subdirectory, added and run it"
