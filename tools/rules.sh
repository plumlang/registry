#!/bin/sh
# SPDX-License-Identifier: MIT WITH Plumlang-trademarks
#
# The rules tools/orchard.py applies to a bundle's plum.toml, without plum:
# the version ranges it takes in [dependencies] and in `plum = ...` (the
# same as plum_semver_range_parse in plumlang/plumlang's src/util/semver.c),
# and the refusal of [registries]. Each case goes through add-version with a
# bundle made here, into a fresh copy of the registry, and validate checks
# the index that results.
#
# Usage: sh tools/rules.sh
set -u
root=$(cd "$(dirname "$0")/.." && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
fail() {
    echo "rules: FAIL: $*"
    exit 1
}
# in a workflow, tools/orchard.py would write its answers there instead
unset GITHUB_OUTPUT ORCHARD_MESSAGE

mkdir -p "$tmp/registry"
cp -R "$root/tools" "$tmp/registry/tools"

python3 - "$tmp/registry" <<'PY' || fail "see above"
import json, os, subprocess, sys

registry = sys.argv[1]
orchard = os.path.join(registry, "tools", "orchard.py")
sys.path.insert(0, os.path.join(registry, "tools"))
from orchard import range_problem

# Ranges plum takes in plum.toml.
GOOD = [
    "*", "  *", "1.2", "^1.2", "^0", "^0.0", "^0.0.0", "~1.2.3", "~0", "=1.2.3", "=0.0.0",
    ">=1.2", ">= 1.2", " ^1.2", "^999999999",
    # >, < and <=
    ">1.2", ">1.2.3", ">0", "<2", "<2.0", "<0.0.1", "<= 1.2.3", "<=1.2", "<=0",
    # several, all of which must hold
    ">=1.2, <1.5", ">=1.2,<1.5", ">=1.2 , <1.5", ">=1.2 ,<1.5", ">=1.0, <2.0, >1.1",
    ">=1.0, *", "*, *", ">=1.2, <1.2.1", ">=1.2, <=1.2", ">1.2, <=1.3", "~1, >=1.9",
]
# Text plum refuses, which Orchard must refuse too.
BAD = [
    "", " ", "* ", "^1.2 ", ">=1.2, <1.5 ", "\t>=1.0", ">=1.0\t", ">=1.0,\t<2", ">=1.0\n",
    "1.x", "^1.2.3.4", "^01.2", "latest", ">=1000000000", "1.2.",
    # plum's parser lets a '.' after the third part through; that is a slip
    # in plum, not a form of range, and Orchard has never taken it
    "1.2.3.", ">=1.2.3., <2",
    # no prerelease in plum.toml, and none at all after >, < and <=
    "^1.0.0-beta", "=1.0.0-beta", "<1.0.0-rc.1", "1.0.0+build",
    # operators plum doesn't have
    "<<2", ">>1", "=>1", "=<1", "==1.0", "!=1.0", "|| 1", ">=1 || <2", ">=1.0 <2.0",
    # no version is in it
    "<0", "<0.0", "<0.0.0",
    # commas with nothing between, or no requirement on one side
    ">=1.0,", ", <2", ">=1.0,,<2", ",",
    # requirements no version meets together
    ">=2.0, <1.0", ">=1.2, <1.2", ">=1.3, <1.3.0", ">1.2, <1.3", ">=1.2, <=1.1, *",
]
failed = []
for r in GOOD:
    if range_problem(r):
        failed.append(f"refused {r!r}: {range_problem(r)}")
for r in BAD:
    if not range_problem(r):
        failed.append(f"took {r!r}")
for value in (None, 1, ["^1.0"]):
    if not range_problem(value):
        failed.append(f"took {value!r}, which isn't a string")


def bundle(name, version, toml):
    data = {"files": {"plum.toml": toml, "lib.plum": "branch f() -> int => 1\n"},
            "format": 1, "name": name, "version": version}
    raw = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    path = os.path.join(registry, f"{name}-{version}.plumpkg")
    with open(path, "wb") as f:
        f.write(raw)
    return path


def publish(name, version, toml, message=None):
    path = bundle(name, version, toml)
    env = dict(os.environ)
    if message:
        env["ORCHARD_MESSAGE"] = message
    return subprocess.run(
        [sys.executable, orchard, "add-version", path, "--package", name, "--owner", "someone",
         "--repository", "https://github.com/someone/" + name],
        capture_output=True, text=True, env=env)


def manifest(name, version, plum=None, deps=None, extra=""):
    toml = (f'[package]\nname = "{name}"\nversion = "{version}"\nentry = "lib.plum"\n'
            f'repository = "https://github.com/someone/{name}"\n')
    if plum is not None:
        toml += f"plum = {json.dumps(plum)}\n"
    if deps:
        toml += "\n[dependencies]\n" + "".join(f"{d} = {json.dumps(r)}\n" for d, r in deps.items())
    return toml + extra


# Every range, in [dependencies] and as plum, through add-version.
patch = 0
for field in ("dependency", "plum"):
    for r in GOOD + BAD:
        version = f"1.0.{patch}"
        toml = manifest("ranges", version, plum=r if field == "plum" else None,
                        deps={"colors": r} if field == "dependency" else None)
        done = publish("ranges", version, toml)
        if r in GOOD and done.returncode != 0:
            failed.append(f"add-version refused the {field} {r!r}: {done.stdout.strip()}")
        if r in BAD and done.returncode == 0:
            failed.append(f"add-version took the {field} {r!r}")
        if done.returncode == 0:
            patch += 1

# What add-version recorded is in the index as it was, and validate takes it.
index = json.load(open(os.path.join(registry, "index", "ra", "ranges.json")))
recorded = [v["dependencies"].get("colors") for v in index["versions"]]
recorded += [v["plum"] for v in index["versions"]]
for r in GOOD:
    if r not in recorded:
        failed.append(f"the index doesn't have {r!r}")
done = subprocess.run([sys.executable, orchard, "validate"], capture_output=True, text=True)
if done.returncode != 0:
    failed.append(f"validate: {done.stdout.strip()}")

# validate refuses an index whose ranges plum wouldn't take.
path = os.path.join(registry, "index", "ra", "ranges.json")
kept = open(path).read()
for key, value in (("plum", ">=2.0, <1.0"), ("plum", "<1.0.0-rc.1"), ("dependencies", {"colors": ">1,"})):
    changed = json.loads(kept)
    changed["versions"][0][key] = value
    with open(path, "w") as f:
        json.dump(changed, f, indent=2)
        f.write("\n")
    done = subprocess.run([sys.executable, orchard, "validate"], capture_output=True, text=True)
    if done.returncode == 0:
        failed.append(f"validate took {key} = {value!r}")
with open(path, "w") as f:
    f.write(kept)

# A package that points at a private registry is refused, with a reply that
# says why, however the table is written.
message = os.path.join(registry, "message.md")
for extra in ('\n[registries.acme]\nurl = "https://orchard.acme.example"\npackages = ["acme-auth"]\n',
              '\n[registries]\n',
              'registries.acme.url = "https://orchard.acme.example"\n',
              '\n["registries".acme]\npackages = []\n'):
    toml = manifest("private", "1.0.0", deps={"acme-auth": "^1.0"})
    # a dotted key belongs at the top, before any table
    toml = extra + toml if extra.startswith("registries.") else toml + extra
    open(message, "w").close()
    done = publish("private", "1.0.0", toml, message)
    reply = open(message).read()
    if done.returncode == 0:
        failed.append(f"add-version took a plum.toml with {extra.strip()!r}")
    elif "[registries]" not in reply or "private registries" not in reply:
        failed.append(f"the reply for {extra.strip()!r} doesn't say why: {reply!r}")
if os.path.exists(os.path.join(registry, "index", "pr", "private.json")):
    failed.append("a refused package reached the index")
# the same package without [registries] is published
done = publish("private", "1.0.0", manifest("private", "1.0.0"))
if done.returncode != 0:
    failed.append(f"add-version refused a package without [registries]: {done.stdout.strip()}")

# API docs: add-docs takes whole signatures and refuses ones plum doc cut
# short before 2.6.0 (the five in docs/ that plum 2.5.0 got wrong, and a
# bracketed type), whose brackets don't balance.
def docs_with(signature):
    member = {"kind": "method", "name": "m", "id": "T.m", "signature": signature}
    item = {"kind": "tree", "name": "T", "id": "T", "signature": "T", "members": [member]}
    return {"format": 1, "package": {"name": "private", "version": "1.0.0"},
            "modules": [{"name": "private", "items": [item]}]}

def add_docs(data):
    path = os.path.join(registry, "doc.json")
    with open(path, "w") as f:
        json.dump(data, f)
    return subprocess.run([sys.executable, orchard, "add-docs", "private", "1.0.0", path],
                          capture_output=True, text=True)

WHOLE = ["weekday(days: int) -> int", "on_close: ((int) -> int)?", 'OPEN: str = "(["',
         "pairs: list[(str, int)]", 'run(f: (int) -> str = (x) => "{x}") -> str']
CUT = ["weekday(days: int) -> int => (", "bool(name: str) -> bool => (", "on_close: (int) -> int)?",
       "coin() -> bool => (", 'TAG: str = "(', "items: list[int"]
for sig in WHOLE:
    done = add_docs(docs_with(sig))
    if done.returncode != 0:
        failed.append(f"add-docs refused the signature {sig!r}: {done.stdout.strip()}")
for sig in CUT:
    done = add_docs(docs_with(sig))
    if done.returncode == 0:
        failed.append(f"add-docs took the signature {sig!r}, which was cut short")
    elif "cut short" not in done.stdout:
        failed.append(f"the refusal of {sig!r} doesn't say why: {done.stdout.strip()!r}")
add_docs(docs_with(WHOLE[0]))
if subprocess.run([sys.executable, orchard, "validate"], capture_output=True).returncode != 0:
    failed.append("validate refused docs add-docs took")
# validate refuses a docs file that was edited to hold a cut signature
with open(os.path.join(registry, "docs", "private", "1.0.0.json"), "w") as f:
    json.dump(docs_with(CUT[0]), f)
if subprocess.run([sys.executable, orchard, "validate"], capture_output=True).returncode == 0:
    failed.append("validate took a docs file with a signature cut short")
os.remove(os.path.join(registry, "docs", "private", "1.0.0.json"))

for f in failed:
    print("rules:", f)
if failed:
    sys.exit(1)
print(f"rules: {len(GOOD)} ranges taken and {len(BAD)} refused, in dependencies and plum; "
      f"[registries] refused; {len(WHOLE)} doc signatures taken and {len(CUT)} cut short refused")
PY
