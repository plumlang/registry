#!/usr/bin/env python3
# SPDX-License-Identifier: MIT WITH Plumlang-trademarks
"""Keep the Orchard index: the tool behind the registry's workflows.

    python3 tools/orchard.py validate
        Check the whole index: every index file against its schema and the
        name rules, every bundle against its sha256, and search.json.
    python3 tools/orchard.py parse-issue publish|yank
        Read a publish or yank request (the issue form's body, in the
        ISSUE_BODY environment variable), check every field with strict
        patterns, and write them to $GITHUB_OUTPUT.
    python3 tools/orchard.py package-dir CHECKOUT [DIRECTORY]
        Find the package in a checked-out tag: CHECKOUT, or its DIRECTORY
        (a relative path of plain parts). Refuses a path that leaves the
        checkout, goes through a symbolic link, has no plum.toml, or a
        package that holds a symbolic link. Prints the package's path.
    python3 tools/orchard.py add-version BUNDLE --package NAME --owner LOGIN --repository URL
                                         [--directory DIR] [--tag TAG]
        Record a bundle that `plum package` made: check it, check ownership
        and that the version is new and higher, then write
        packages/NAME/VERSION.plumpkg, index/NA/NAME.json and search.json.
        DIR is the package's directory in the repository, if it isn't the
        top; TAG is the tag it was built from.
    python3 tools/orchard.py unpack BUNDLE DIR
        Check a bundle and write its files into DIR (new or empty), for
        `plum doc` to read.
    python3 tools/orchard.py add-docs NAME VERSION DOC_JSON
        Record the API docs of a published version: what
        `plum doc DIR --format json` wrote for its unpacked bundle, checked,
        as docs/NAME/VERSION.json. A signature whose brackets don't balance
        was cut short (plum 2.5.0 does that) and is refused.
    python3 tools/orchard.py docs PLUM
        Make the docs/NAME/VERSION.json that are missing, with the plum at
        PLUM (2.6.0 or later): unpack each bundle and run `plum doc` on it.
        A version whose docs can't be made is reported and left without.
    python3 tools/orchard.py yank NAME VERSION --owner LOGIN
        Mark a version yanked.
    python3 tools/orchard.py search
        Write search.json again from the index.

The formats are described in plumlang/plumlang's docs/orchard.md. Messages
for the issue go to the file named by ORCHARD_MESSAGE, when it is set.
Only the Python standard library is used (3.11 or later, for tomllib).
"""

import datetime
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import tomllib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAX_BUNDLE = 1048576
MAX_DOCS = 4194304  # docs/NAME/VERSION.json, from plum doc
# The first plum whose `plum doc` writes every signature whole.
DOC_PLUM = "2.6.0"

# Names a package can't have: the first part of every standard module of
# plum (`plum stdlib`), and reserved words. plum package refuses them too;
# keep this list in step with it.
RESERVED = {
    "math", "str", "io", "os", "time", "fs", "json", "task", "net", "hash",
    "plum", "std", "stdlib", "orchard",
}
# Plumlang's keywords: `seed NAME` (with '-' as '_') couldn't name these.
KEYWORDS = {
    "and", "as", "bad", "branch", "break", "catch", "continue", "else", "false",
    "finally", "for", "good", "if", "in", "is", "kind", "match", "none", "not",
    "or", "plant", "return", "root", "seed", "self", "spawn", "super", "throw",
    "trait", "tree", "true", "try", "weak", "while",
}

NAME = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*")
VERSION = re.compile(r"(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})")
PARTIAL = r"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){0,2}"
# A version range, as plum_semver_range_parse in plumlang/plumlang's
# src/util/semver.c reads plum.toml: requirements joined by ',', all of which
# must hold. A requirement is '*' or an operator (>=, <=, >, <, ^, ~, =, or
# none for ^) and one to three parts of a plain version, with no prerelease.
# Spaces (only ' ') may come before a requirement, after its operator and
# before a ','; nothing may follow the last requirement. range_problem also
# refuses a range no version meets, as plum does.
REQUIREMENT = r" *(?:\*|(?:(?:>=|<=|[<>^~=]) *)?" + PARTIAL + ")"
RANGE = re.compile(REQUIREMENT + r"(?: *," + REQUIREMENT + ")*")
SHA = re.compile(r"[0-9a-f]{64}")
LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38}")
REPOSITORY = re.compile(r"https://github\.com/([A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38})/([A-Za-z0-9._-]{1,100})")
TAG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/+-]{0,99}")
PART = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
DEVICES = {"con", "prn", "aux", "nul"} | {f"com{i}" for i in range(1, 10)} | {f"lpt{i}" for i in range(1, 10)}
TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")


class Refused(Exception):
    """A request or an index that breaks a rule: the message says which."""


def say(message):
    """Print a message, and keep it for the issue's reply."""
    print(message)
    path = os.environ.get("ORCHARD_MESSAGE")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(message + "\n")


def name_problem(name):
    if not isinstance(name, str) or not 2 <= len(name) <= 40:
        return "a package name has 2 to 40 characters"
    if not NAME.fullmatch(name):
        return ("a package name has lowercase letters, digits and single '-', "
                "starts with a letter and doesn't end with '-'")
    if name in RESERVED:
        return f"'{name}' is a standard module's name, or reserved"
    if name.replace("-", "_") in KEYWORDS:
        return f"'{name}' is a keyword of Plumlang"
    return None


def version_key(version):
    return tuple(int(p) for p in version.split("."))


def range_bounds(requirement):
    """One requirement of a range RANGE took: the lowest version in it and
    the first one above it (None: no limit), as plum's parse_one."""
    requirement = requirement.strip(" ")
    if requirement == "*":
        return (0, 0, 0), None
    op = re.match(r"(?:>=|<=|[<>^~=])?", requirement).group()
    numbers = [int(p) for p in requirement[len(op):].strip(" ").split(".")]
    count = len(numbers)
    v = tuple(numbers + [0] * (3 - count))
    # the version after every one that starts with these parts
    after = ((v[0], v[1], v[2] + 1) if count == 3 else
             (v[0], v[1] + 1, 0) if count == 2 else (v[0] + 1, 0, 0))
    if op in ("", "^"):  # the left-most non-zero part stays
        if v[0] > 0 or count == 1:
            return v, (v[0] + 1, 0, 0)
        if v[1] > 0 or count == 2:
            return v, (0, v[1] + 1, 0)
        return v, (0, 0, v[2] + 1)
    if op == "~":
        return v, (v[0] + 1, 0, 0) if count == 1 else (v[0], v[1] + 1, 0)
    if op == "=":
        return v, after
    if op == ">=":
        return v, None
    if op == ">":  # >1.2 is >=1.3.0
        return after, None
    if op == "<":
        return (0, 0, 0), v
    return (0, 0, 0), after  # <=1.2 is <1.3.0


def range_problem(text):
    """Why text isn't a version range plum takes in plum.toml, or None."""
    if not isinstance(text, str) or not RANGE.fullmatch(text):
        return ("a range is ^1.2, ~1.2.3, =1.2.3, >=1.2, >1.2, <2, <=1.2, a bare 1.2 or *, "
                "or several joined by commas, like \">=1.2, <1.5\"")
    low, high = (0, 0, 0), None
    for requirement in text.split(","):
        one_low, one_high = range_bounds(requirement)
        if one_high is not None and one_low >= one_high:
            return "no version is in it"
        low = max(low, one_low)
        if one_high is not None and (high is None or one_high < high):
            high = one_high
    if high is not None and low >= high:
        return "no version meets all of its requirements"
    return None


def path_problem(path):
    """The rules of plum's plum_package_path_problem (src/orchard/manifest.c)."""
    if not 1 <= len(path) <= 200:
        return "a path has 1 to 200 characters"
    parts = path.split("/")
    if len(parts) > 16:
        return "a path is at most 16 directories deep"
    for part in parts:
        if not PART.fullmatch(part) or part.endswith(".") or len(part) > 100:
            return "each part is letters, digits, '_', '-' and '.', not starting with '.' or '-'"
        if part.split(".")[0].lower() in DEVICES:
            return "a device name like CON or NUL"
    last = parts[-1]
    if last.endswith(".plum") and len(last) > 5:
        return None
    if len(parts) == 1 and (path in ("plum.toml", "README.md") or path.startswith("LICENSE")):
        return None
    return "a package holds .plum files, and plum.toml, README.md and LICENSE* at its top"


def directory_problem(directory):
    """A package's directory in its repository: a relative path of plain parts."""
    if not isinstance(directory, str) or not 1 <= len(directory) <= 200:
        return "a directory has 1 to 200 characters"
    if "\\" in directory:
        return "no backslashes: separate the parts with '/'"
    if directory.startswith("/"):
        return "a path relative to the top of the repository, not starting with '/'"
    parts = directory.split("/")
    if len(parts) > 16:
        return "a directory is at most 16 levels deep"
    for part in parts:
        if part in ("", ".", ".."):
            return "no '.', '..' or empty parts"
        if part.startswith("."):
            return "no hidden parts (starting with '.')"
        if not PART.fullmatch(part) or len(part) > 100:
            return "each part is letters, digits, '_', '-' and '.', not starting with '-'"
    return None


def index_path(name):
    return os.path.join(ROOT, "index", name[:2], name + ".json")


def bundle_path(name, version):
    return os.path.join(ROOT, "packages", name, version + ".plumpkg")


def docs_path(name, version):
    return os.path.join(ROOT, "docs", name, version + ".json")


def read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")


def check_bundle(raw, name=None, version=None):
    """A bundle's bytes, checked: its manifest (as a dict) and files."""
    if len(raw) > MAX_BUNDLE:
        raise Refused(f"the bundle is {len(raw)} bytes; the limit is {MAX_BUNDLE}")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as e:
        raise Refused(f"the bundle isn't UTF-8 JSON: {e}")
    if not isinstance(data, dict) or sorted(data) != ["files", "format", "name", "version"]:
        raise Refused("a bundle has exactly files, format, name and version")
    if data["format"] != 1:
        raise Refused("the bundle's format isn't 1")
    if name is not None and data["name"] != name:
        raise Refused(f"the bundle is of '{data['name']}', not '{name}'")
    if version is not None and data["version"] != version:
        raise Refused(f"the bundle is version {data['version']}, not {version}")
    files = data["files"]
    if not isinstance(files, dict) or "plum.toml" not in files:
        raise Refused("the bundle has no plum.toml")
    lowered = set()
    for path, text in files.items():
        problem = path_problem(path)
        if problem:
            raise Refused(f"the bundle has a bad path '{path}': {problem}")
        if path.lower() in lowered:
            raise Refused(f"the bundle has two files named '{path}' but for case")
        lowered.add(path.lower())
        if not isinstance(text, str) or "\0" in text:
            raise Refused(f"'{path}' isn't text")
    # the bytes plum package writes: sorted keys, no spaces
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    if canonical.encode("utf-8") != raw:
        raise Refused("the bundle isn't in the form plum package writes (sorted keys, no spaces)")
    try:
        manifest = tomllib.loads(files["plum.toml"])
    except tomllib.TOMLDecodeError as e:
        raise Refused(f"the bundle's plum.toml isn't TOML: {e}")
    if "registries" in manifest:
        # [registries.NAME], or any registries.* key: plum would fetch those
        # packages from a private registry, which Orchard's users can't reach.
        raise Refused("plum.toml has a `[registries]` table. A package on Orchard can't point at "
                      "private registries: the people who install it couldn't reach them. Remove "
                      "`[registries]`, depend only on packages published on Orchard, and tag a "
                      "new release.")
    package = manifest.get("package", {})
    if not isinstance(package, dict):
        raise Refused("the bundle's plum.toml has no [package] table")
    if package.get("name") != data["name"] or package.get("version") != data["version"]:
        raise Refused("the bundle's plum.toml names another package or version")
    if "plum" in package and range_problem(package["plum"]):
        raise Refused(f"plum = {package['plum']!r} isn't valid: {range_problem(package['plum'])}")
    deps = manifest.get("dependencies", {})
    if not isinstance(deps, dict):
        raise Refused("[dependencies] in plum.toml is a table")
    for dep, rng in deps.items():
        problem = name_problem(dep) or range_problem(rng)
        if problem:
            raise Refused(f"the dependency {dep} = {rng!r} isn't valid: {problem}")
    return manifest, files


def check_docs(raw, name, version):
    """The bytes of `plum doc --format json` for a version, checked: its data."""
    if len(raw) > MAX_DOCS:
        raise Refused(f"the docs are {len(raw)} bytes; the limit is {MAX_DOCS}")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as e:
        raise Refused(f"the docs aren't UTF-8 JSON: {e}")
    if not isinstance(data, dict) or data.get("format") != 1:
        raise Refused("the docs aren't plum doc's JSON, format 1")
    package = data.get("package")
    if not isinstance(package, dict) or package.get("name") != name or package.get("version") != version:
        raise Refused(f"the docs are of another package or version than {name} {version}")
    if not isinstance(data.get("modules"), list):
        raise Refused("the docs have no list of modules")
    for item in doc_items(data["modules"]):
        sig = item.get("signature")
        if isinstance(sig, str) and not brackets_balance(sig):
            raise Refused(f"the signature {sig[:200]!r} was cut short: make the docs "
                          f"with plum {DOC_PLUM} or later")
    return data


def doc_items(items):
    """Every module, item and member in plum doc's JSON, nested ones too."""
    for item in items if isinstance(items, list) else []:
        if isinstance(item, dict):
            yield item
            yield from doc_items(item.get("items"))
            yield from doc_items(item.get("members"))


def brackets_balance(text):
    """Whether every ( and [ outside a string in text is closed, in order.
    plum doc before 2.6.0 cut some signatures short: `f(a: int) -> int => (`
    for a function whose body starts with a bracket, and `(int) -> int)?` for
    a bracketed type. Both leave a bracket unmatched."""
    want = []
    quoted = False
    for i, c in enumerate(text):
        if c == '"' and (i == 0 or text[i - 1] != "\\"):
            quoted = not quoted
        elif quoted:
            continue
        elif c in "([":
            want.append(")" if c == "(" else "]")
        elif c in ")]":
            if not want or want.pop() != c:
                return False
    return not want and not quoted


# ------------------------------------------------------------------
# The whole index
# ------------------------------------------------------------------

def load_index(name):
    path = index_path(name)
    return read_json(path) if os.path.exists(path) else None


def all_indexes():
    out = []
    base = os.path.join(ROOT, "index")
    for prefix in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        for file in sorted(os.listdir(os.path.join(base, prefix))):
            out.append((prefix, file, read_json(os.path.join(base, prefix, file))))
    return out


def search_data():
    packages = []
    for _, _, index in all_indexes():
        versions = sorted(index["versions"], key=lambda v: version_key(v["version"]))
        live = [v for v in versions if not v["yanked"]]
        newest = (live or versions)[-1]
        entry = {
            "name": index["name"],
            "version": newest["version"],
            "description": index["description"],
            "keywords": index["keywords"],
            "repository": index["repository"],
        }
        if "directory" in index:
            entry["directory"] = index["directory"]
        if not live:
            entry["yanked"] = True
        packages.append(entry)
    packages.sort(key=lambda p: p["name"])
    return {"packages": packages}


def write_search():
    write_json(os.path.join(ROOT, "search.json"), search_data())


def validate_index(prefix, file, index):
    where = f"index/{prefix}/{file}"
    keys = ["name", "owners", "description", "repository", "keywords", "versions"]
    with_directory = keys[:4] + ["directory"] + keys[4:]
    if not isinstance(index, dict) or list(index) not in (keys, with_directory):
        raise Refused(f"{where}: the keys are {', '.join(keys)}, in that order, "
                      f"with directory after repository if the package has one")
    name = index["name"]
    problem = name_problem(name)
    if problem:
        raise Refused(f"{where}: {problem}")
    if file != name + ".json" or prefix != name[:2]:
        raise Refused(f"{where}: belongs at index/{name[:2]}/{name}.json")
    owners = index["owners"]
    if not isinstance(owners, list) or not owners or not all(isinstance(o, str) and LOGIN.fullmatch(o) for o in owners):
        raise Refused(f"{where}: owners is a list of GitHub logins")
    if not isinstance(index["description"], str) or len(index["description"].encode()) > 300:
        raise Refused(f"{where}: the description is text of at most 300 bytes")
    if not isinstance(index["repository"], str) or not REPOSITORY.fullmatch(index["repository"]):
        raise Refused(f"{where}: repository is https://github.com/OWNER/REPO")
    if "directory" in index and directory_problem(index["directory"]):
        raise Refused(f"{where}: directory: {directory_problem(index['directory'])}")
    if not isinstance(index["keywords"], list) or not all(isinstance(k, str) and re.fullmatch(r"[a-z0-9-]{1,30}", k) for k in index["keywords"]):
        raise Refused(f"{where}: keywords are lowercase words")
    versions = index["versions"]
    if not isinstance(versions, list) or not versions:
        raise Refused(f"{where}: versions is a list of at least one version")
    seen = []
    vkeys = ["version", "sha256", "dependencies", "plum", "published", "yanked"]
    for v in versions:
        if not isinstance(v, dict) or list(v) not in (vkeys, vkeys + ["tag"]):
            raise Refused(f"{where}: each version has {', '.join(vkeys)}, in that order, "
                          f"then the tag it was built from, if recorded")
        if "tag" in v and (not isinstance(v["tag"], str) or tag_problem(v["tag"])):
            raise Refused(f"{where}: {v.get('version')}: tag isn't a tag name")
        if not isinstance(v["version"], str) or not VERSION.fullmatch(v["version"]):
            raise Refused(f"{where}: {v['version']!r} isn't MAJOR.MINOR.PATCH")
        if seen and version_key(v["version"]) <= version_key(seen[-1]):
            raise Refused(f"{where}: versions go from oldest to newest, each once")
        seen.append(v["version"])
        if not isinstance(v["sha256"], str) or not SHA.fullmatch(v["sha256"]):
            raise Refused(f"{where}: {v['version']}: sha256 is 64 lowercase hex digits")
        deps = v["dependencies"]
        if not isinstance(deps, dict) or any(name_problem(d) or range_problem(r) for d, r in deps.items()):
            raise Refused(f"{where}: {v['version']}: dependencies map package names to ranges")
        if range_problem(v["plum"]):
            raise Refused(f"{where}: {v['version']}: plum is a version range")
        if not isinstance(v["published"], str) or not TIME.fullmatch(v["published"]):
            raise Refused(f"{where}: {v['version']}: published is YYYY-MM-DDTHH:MM:SSZ")
        if not isinstance(v["yanked"], bool):
            raise Refused(f"{where}: {v['version']}: yanked is true or false")
        path = bundle_path(name, v["version"])
        if not os.path.exists(path):
            raise Refused(f"{where}: {v['version']}: packages/{name}/{v['version']}.plumpkg is missing")
        with open(path, "rb") as f:
            raw = f.read()
        if hashlib.sha256(raw).hexdigest() != v["sha256"]:
            raise Refused(f"packages/{name}/{v['version']}.plumpkg doesn't match its sha256 in {where}")
        manifest, _ = check_bundle(raw, name, v["version"])
        if manifest.get("dependencies", {}) != deps:
            raise Refused(f"{where}: {v['version']}: dependencies differ from the bundle's plum.toml")
    return seen


def cmd_validate(_args):
    count = 0
    listed = set()
    for prefix, file, index in all_indexes():
        try:
            for version in validate_index(prefix, file, index):
                listed.add(f"{index['name']}/{version}.plumpkg")
        except (KeyError, TypeError) as e:
            raise Refused(f"index/{prefix}/{file}: malformed ({e})")
        count += 1
    base = os.path.join(ROOT, "packages")
    for name in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        for file in sorted(os.listdir(os.path.join(base, name))):
            if f"{name}/{file}" not in listed:
                raise Refused(f"packages/{name}/{file} isn't in any index file")
    documented = 0
    base = os.path.join(ROOT, "docs")
    for name in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        for file in sorted(os.listdir(os.path.join(base, name))):
            version = file[:-len(".json")] if file.endswith(".json") else ""
            if f"{name}/{version}.plumpkg" not in listed:
                raise Refused(f"docs/{name}/{file} isn't the docs of a published version")
            with open(os.path.join(base, name, file), "rb") as f:
                try:
                    check_docs(f.read(), name, version)
                except Refused as e:
                    raise Refused(f"docs/{name}/{file}: {e}")
            documented += 1
    path = os.path.join(ROOT, "search.json")
    if not os.path.exists(path) or read_json(path) != search_data():
        raise Refused("search.json is out of date: run python3 tools/orchard.py search")
    say(f"orchard: {count} packages, {len(listed)} versions, every bundle matches its sha256, "
        f"{documented} with API docs")


# ------------------------------------------------------------------
# Requests: the issue forms
# ------------------------------------------------------------------

def form_fields(body):
    """The answers of an issue form: '### Label' then the text."""
    fields = {}
    label = None
    lines = []
    for line in body.replace("\r\n", "\n").split("\n"):
        if line.startswith("### "):
            if label is not None:
                fields[label] = "\n".join(lines).strip()
            label = line[4:].strip()
            lines = []
        elif label is not None:
            lines.append(line)
    if label is not None:
        fields[label] = "\n".join(lines).strip()
    return {k: ("" if v == "_No response_" else v) for k, v in fields.items()}


def field(fields, label, pattern, what, optional=False):
    value = fields.get(label, "")
    if value == "" and optional:
        return ""
    if len(value) > 200 or not pattern.fullmatch(value):
        raise Refused(f"**{label}**: `{value[:80]}` isn't {what}")
    return value


def tag_problem(tag):
    if not TAG.fullmatch(tag) or ".." in tag or tag.endswith(".lock") or tag.endswith("/"):
        return "not a tag name git allows"
    return None


def cmd_parse_issue(args):
    kind = args[0] if args else ""
    fields = form_fields(os.environ.get("ISSUE_BODY", ""))
    out = {}
    out["package"] = field(fields, "Package", NAME, "a package name")
    problem = name_problem(out["package"])
    if problem:
        raise Refused(f"**Package**: {problem}")
    if kind == "publish":
        out["repository"] = field(fields, "Repository", REPOSITORY, "https://github.com/OWNER/REPO")
        if out["repository"].endswith(".git"):
            out["repository"] = out["repository"][:-4]
        if out["repository"].rsplit("/", 1)[1] in ("", ".", ".."):
            raise Refused("**Repository**: that isn't a repository's name")
        out["tag"] = field(fields, "Tag", TAG, "a tag (letters, digits, '.', '_', '-', '+', '/')")
        if tag_problem(out["tag"]):
            raise Refused("**Tag**: that isn't a tag name git allows")
        # "Folder" is the field's earlier name, in requests opened before.
        label = "Directory" if "Directory" in fields else "Folder"
        directory = fields.get(label, "")
        if directory.endswith("/"):
            directory = directory[:-1]
        if directory:
            problem = directory_problem(directory)
            if problem:
                raise Refused(f"**Directory**: `{directory[:80]}` isn't a directory like "
                              f"packages/weather: {problem}")
        out["directory"] = directory
    elif kind == "yank":
        out["version"] = field(fields, "Version", VERSION, "a version, MAJOR.MINOR.PATCH")
    else:
        raise Refused("parse-issue publish|yank")
    target = os.environ.get("GITHUB_OUTPUT")
    lines = "".join(f"{k}={v}\n" for k, v in out.items())
    if target:
        with open(target, "a", encoding="utf-8") as f:
            f.write(lines)
    else:
        sys.stdout.write(lines)


# ------------------------------------------------------------------
# Changing the index
# ------------------------------------------------------------------

def option(args, name):
    if name not in args or args.index(name) + 1 >= len(args):
        raise Refused(f"{name} is needed")
    return args[args.index(name) + 1]


def same_repository(a, b):
    def norm(u):
        u = (u or "").strip().rstrip("/")
        return (u[:-4] if u.endswith(".git") else u).lower()
    return norm(a) == norm(b)


def cmd_add_version(args):
    bundle = args[0]
    package = option(args, "--package")
    owner = option(args, "--owner")
    repository = option(args, "--repository")
    directory = option(args, "--directory") if "--directory" in args else ""
    tag = option(args, "--tag") if "--tag" in args else ""
    if directory and directory_problem(directory):
        raise Refused(f"directory '{directory}': {directory_problem(directory)}")
    if tag and tag_problem(tag):
        raise Refused(f"'{tag}' isn't a tag name")
    if not LOGIN.fullmatch(owner):
        raise Refused(f"'{owner}' isn't a GitHub login")
    with open(bundle, "rb") as f:
        raw = f.read()
    manifest, _ = check_bundle(raw, package)
    meta = manifest["package"]
    version = meta["version"]
    if not VERSION.fullmatch(version):
        raise Refused(f"{version!r} isn't MAJOR.MINOR.PATCH")
    if not same_repository(meta.get("repository"), repository):
        raise Refused(f"plum.toml says repository = {meta.get('repository')!r}, "
                      f"but the request is for {repository}")
    index = load_index(package)
    if index is None:
        index = {"name": package, "owners": [owner], "description": "", "repository": repository,
                 "keywords": [], "versions": []}
        say(f"`{package}` is a new package; **@{owner}** owns it.")
    elif owner.lower() not in (o.lower() for o in index["owners"]):
        raise Refused(f"`{package}` belongs to {', '.join('@' + o for o in index['owners'])}; "
                      f"only an owner can publish it")
    if index["versions"]:
        newest = max(index["versions"], key=lambda v: version_key(v["version"]))["version"]
        if version_key(version) <= version_key(newest):
            raise Refused(f"{package} {version} isn't newer than {newest}, the latest published "
                          f"(yanked ones count): raise the version")
    index = {
        "name": index["name"],
        "owners": index["owners"],
        "description": meta.get("description", ""),
        "repository": repository,
        **({"directory": directory} if directory else {}),
        "keywords": meta.get("keywords", []),
        "versions": index["versions"],
    }
    entry = {
        "version": version,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "dependencies": manifest.get("dependencies", {}),
        "plum": meta.get("plum", "*"),
        "published": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "yanked": False,
    }
    if tag:
        entry["tag"] = tag
    index["versions"].append(entry)
    path = bundle_path(package, version)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(raw)
    write_json(index_path(package), index)
    write_search()
    validate_index(package[:2], package + ".json", index)
    say(f"Published **{package} {version}** (sha256 `{hashlib.sha256(raw).hexdigest()}`).")
    say(f"Install it with `plum add {package}`.")
    print(f"version={version}")
    target = os.environ.get("GITHUB_OUTPUT")
    if target:
        with open(target, "a", encoding="utf-8") as f:
            f.write(f"version={version}\n")


def unpack(bundle, directory):
    """Check a bundle and write its files into `directory`, new or empty."""
    with open(bundle, "rb") as f:
        _, files = check_bundle(f.read())
    if os.path.exists(directory) and os.listdir(directory):
        raise Refused(f"{directory} isn't empty")
    for path, text in files.items():
        # check_bundle allowed only plain relative paths (path_problem)
        target = os.path.join(directory, *path.split("/"))
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "w", encoding="utf-8", newline="") as f:
            f.write(text)


def cmd_unpack(args):
    unpack(args[0], args[1])


def add_docs(package, version, raw):
    if name_problem(package):
        raise Refused(f"'{package}' isn't a package name")
    index = load_index(package)
    if index is None or version not in (v["version"] for v in index["versions"]):
        raise Refused(f"{package} has no published version {version}")
    write_json(docs_path(package, version), check_docs(raw, package, version))


def cmd_add_docs(args):
    package, version, doc = args[0], args[1], args[2]
    with open(doc, "rb") as f:
        add_docs(package, version, f.read())
    say(f"API docs: https://plum.elixpo.com/packages/{package}/docs/ once the site is rebuilt.")


def cmd_docs(args):
    plum = args[0]
    made = failed = 0
    for _prefix, _file, index in all_indexes():
        name = index["name"]
        for v in index["versions"]:
            version = v["version"]
            if os.path.exists(docs_path(name, version)):
                continue
            with tempfile.TemporaryDirectory() as tmp:
                source = os.path.join(tmp, "package")
                unpack(bundle_path(name, version), source)
                run = subprocess.run([plum, "doc", source, "--format", "json", "--out", "-"],
                                     capture_output=True, timeout=120)
                if run.returncode != 0:
                    print(f"{name} {version}: plum doc failed: "
                          f"{run.stderr.decode('utf-8', 'replace').strip()[:500]}")
                    failed += 1
                    continue
                try:
                    add_docs(name, version, run.stdout)
                except Refused as e:
                    print(f"{name} {version}: {e}")
                    failed += 1
                    continue
            made += 1
    print(f"docs: {made} made, {failed} failed")
    if failed:
        raise Refused(f"{failed} version(s) have no docs")


def cmd_package_dir(args):
    """The package's directory in a checkout, checked; printed."""
    if not 1 <= len(args) <= 2:
        raise Refused("package-dir CHECKOUT [DIRECTORY]")
    checkout = os.path.realpath(args[0])
    directory = args[1] if len(args) == 2 else ""
    where = f"`{directory}`" if directory else "the top of the repository"
    if directory:
        problem = directory_problem(directory)
        if problem:
            raise Refused(f"the directory `{directory}` isn't usable: {problem}")
    path = checkout
    for part in directory.split("/") if directory else []:
        path = os.path.join(path, part)
        if os.path.islink(path):
            raise Refused(f"{where} goes through a symbolic link: give the real directory")
        if not os.path.isdir(path):
            raise Refused(f"the tag has no directory {where}")
    if os.path.realpath(path) != path:
        raise Refused(f"{where} isn't inside the repository")
    manifest = os.path.join(path, "plum.toml")
    if os.path.islink(manifest) or not os.path.isfile(manifest):
        raise Refused(f"{where} has no plum.toml at the tag")
    for top, dirs, files in os.walk(path):
        # plum package leaves out what starts with '.', so this does too
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for name in dirs + [f for f in files if not f.startswith(".")]:
            if os.path.islink(os.path.join(top, name)):
                rel = os.path.relpath(os.path.join(top, name), checkout)
                raise Refused(f"`{rel}` is a symbolic link: a package holds plain files only")
    print(path)


def cmd_yank(args):
    package, version = args[0], args[1]
    owner = option(args, "--owner")
    index = load_index(package)
    if index is None:
        raise Refused(f"there is no package `{package}`")
    if owner.lower() not in (o.lower() for o in index["owners"]):
        raise Refused(f"only an owner of `{package}` can yank it")
    for v in index["versions"]:
        if v["version"] == version:
            if v["yanked"]:
                raise Refused(f"{package} {version} is already yanked")
            v["yanked"] = True
            write_json(index_path(package), index)
            write_search()
            say(f"Yanked **{package} {version}**. Lock files that have it still install it; "
                f"nothing new will pick it.")
            return
    raise Refused(f"{package} has no version {version}")


def main(argv):
    commands = {
        "validate": cmd_validate,
        "parse-issue": cmd_parse_issue,
        "add-version": cmd_add_version,
        "package-dir": cmd_package_dir,
        "yank": cmd_yank,
        "unpack": cmd_unpack,
        "add-docs": cmd_add_docs,
        "docs": cmd_docs,
        "search": lambda _a: write_search(),
    }
    if len(argv) < 2 or argv[1] not in commands:
        print(__doc__)
        return 2
    try:
        commands[argv[1]](argv[2:])
    except Refused as e:
        say(f"Refused: {e}")
        return 1
    except (IndexError, OSError, subprocess.TimeoutExpired) as e:
        say(f"Refused: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
