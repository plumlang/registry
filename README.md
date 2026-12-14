# Orchard

Orchard is the package registry of [Plumlang](https://github.com/plumlang/plumlang),
a small, fast, memory-safe programming language. This repository is the
registry: an index of every published package, the packages themselves, and
the workflows that publish them. There is no server and there are no
accounts; your GitHub identity is your identity, and every change to the
index is a commit you can read.

```sh
plum search weather
plum add weather
```

```plum
seed weather

drop(weather.forecast("Kolkata"))
```

The `plum` side (the commands, `plum.toml`, `plum.lock`, version ranges and
the formats below in full) is documented in
[docs/orchard.md](https://github.com/plumlang/plumlang/blob/main/docs/orchard.md).

## What is here

| Path | What |
|---|---|
| `index/NA/NAME.json` | One file per package, under the first two letters of its name: its owners, description, repository (and its directory there, for a package that isn't at the top), keywords, and every version with its sha256, dependencies, the Plumlang versions it supports, when it was published, whether it is yanked, and the tag it was built from. |
| `packages/NAME/VERSION.plumpkg` | The bundles: each version's files, as `plum package` made them from the release's tag. |
| `docs/NAME/VERSION.json` | Each version's API documentation: what `plum doc --format json` makes of the files in its bundle. The website shows it at `plum.elixpo.com/packages/NAME/docs/`. |
| `search.json` | Every package's name, newest version, description, keywords, repository and directory, for `plum search` and the website. |
| `examples/hello-orchard/` | The source of `hello-orchard`, the example package. |
| `tools/orchard.py` | Checks the index and records publishes, docs and yanks; used by the workflows. |
| `tools/rules.sh` | Checks, without `plum`, the version ranges and the `[registries]` rule `tools/orchard.py` applies to a bundle's `plum.toml`. |
| `tools/round-trip.sh` | Publishes the example, and a package in a subdirectory of a repository, into a fresh index, then adds and runs them with a real `plum`. |
| `.github/workflows/` | `publish.yml`, `yank.yml` and `validate.yml`, and the shared Elixpo workflows. |

`plum` reads the index from `https://raw.githubusercontent.com/plumlang/registry/main`,
or from the URL in `PLUM_ORCHARD`. A mirror or a CDN can serve the same
files at another address; nothing in `plum` changes.

## Publishing a package

1. Write the package: a directory with a `plum.toml` that has a `name`, a
   `version`, an `entry` (and a `lib`, if what `seed NAME` imports isn't the
   entry), and `repository = "https://github.com/OWNER/REPO"`. The
   repository must be public.
2. In that directory, run `plum package`. It checks the manifest, runs
   `plum check` on every `.plum` file, keeps the files a package may hold
   (`.plum` files, and `plum.toml`, `README.md` and `LICENSE*` at the top),
   and checks that the bundle is under 1 MB. Fix anything it reports.
3. Commit, tag the release (for example `v1.2.0`), and push the tag.
4. Run `plum publish`. It checks the package again and prints a link that
   opens a publish request here, filled in with the package, the repository
   and the tag (`plum publish --tag TAG` for another tag), and the
   package's directory if it isn't at the top of its repository.
5. Submit the request while signed in to GitHub as yourself.

The publish workflow then checks out the tag, runs `plum package` on it
(in the package's directory) with the latest released `plum`, checks the name, the version and that you may
publish it, commits the bundle and the index, and replies on the issue. If
something is wrong it says what; fix it and edit the issue to try again.

The bundle Orchard serves is the one it built from your tag, so what people
install is exactly what is in your repository at that tag.

The workflow also makes the package's API documentation from the `##` doc
comments in the bundle's files, with `plum doc` (it parses them; nothing
runs), and commits it as `docs/NAME/VERSION.json`. The package's page on
[plum.elixpo.com/packages](https://plum.elixpo.com/packages/) links to it.
If `plum doc` can't document the package, the version is published without
docs. Run `plum doc` in your package first to see what readers will get.

### Several packages in one repository

A repository can hold many packages, each in its own directory with its
own `plum.toml` (for example `slugify/plum.toml`). Each package's
`repository` is the repository's URL, and each is published on its own,
from a tag of its own: `plum publish`, run in the package's directory,
fills in the directory and suggests the tag `NAME-vVERSION` (like
`slugify-v1.0.0`). The workflow checks out the tag and runs `plum package`
in that directory. The directory is a path from the top of the repository
of plain parts: no `..`, no leading `/`, no backslashes, no parts starting
with `.`, and no symbolic links on the way or in the package. The index
records it, and the website links to it.
[plumlang/packages](https://github.com/plumlang/packages) is such a
repository.

## Rules

### Names

- A name has 2 to 40 characters: lowercase letters, digits and single
  `-`, starting with a letter and not ending with `-`. In code, a `-` is
  written `_`: `seed hello_orchard`.
- Names of Plumlang's standard modules (`json`, `net`, `hash`, ...) and
  `plum`, `std`, `stdlib` and `orchard` are reserved, as are keywords.
- **The first publisher of a name owns it.** Only its owners publish new
  versions and yank. An owner can ask, in an issue, for others to be added
  as owners.
- Names are not reserved in advance and are not for sale.

### Versions

- Versions are `MAJOR.MINOR.PATCH`. Each new version must be higher than
  every version published before, yanked ones included.
- A published version never changes and is never deleted: its sha256 is in
  people's lock files.
- **Yanking**: an owner opens a "Yank a version" issue. A yanked version
  stays installable from lock files that already have it, so nobody's
  build breaks, but `plum` never chooses it again. Publish a fixed, higher
  version to replace it.

### Dependencies

- The ranges in `[dependencies]` and in `plum = ...` are the ones `plum`
  takes in `plum.toml`: `^1.2`, `~1.2.3`, `=1.2.3`, `>=1.2`, `>1.2`,
  `<2`, `<=1.2`, a bare `1.2` (as `^1.2`), `*`, or several joined by
  commas, all of which must hold: `">=1.2, <1.5"`. A version has one to
  three parts and no prerelease. Spaces may come before a requirement,
  after its operator and before a comma, but not at the end. A range that
  no version meets (`<0`, `">=2.0, <1.0"`) is refused.
- **No private registries.** A package whose `plum.toml` has a
  `[registries]` table is refused: the people who install it from Orchard
  couldn't reach those registries. Depend only on packages published on
  Orchard.

### Content policy

By publishing you confirm that you may publish the code under the licence
it names. Packages that break these rules are removed, and their names may
be taken back:

- **No malware.** Nothing that harms, spies on, or takes over the machines
  or accounts of the people who use it, or that hides what it does.
- **No squatting.** Don't publish names you don't intend to maintain, empty
  or placeholder packages, or names chosen to be mistaken for another
  package or project.
- **No secrets.** Don't publish passwords, tokens, keys or other people's
  personal data. A published version can't be changed: if you published a
  secret, revoke it at once, then report it.
- No code you have no right to publish, and nothing illegal.

Report a package that breaks the rules, or a security problem in one, to
hello@elixpo.com, not in a public issue.

## Running the registry

What the maintainers set up, in the repository's settings:

- **Labels** `publish` and `yank`, which the issue forms add and the
  workflows look for.
- **Actions → General → Workflow permissions**: "Read and write
  permissions" may stay off; the workflows ask for `contents: write` and
  `issues: write` themselves, and only those jobs.
- **Branch protection on `main`**: the publish and yank workflows push their
  commits to `main` with the workflow's token, so `github-actions[bot]` (or
  the GitHub Actions app) must be allowed to bypass the pull request rule.
  Changes by people still go through pull requests, checked by
  `validate.yml`.
- **Variables** (Actions → Variables), both optional:
  - `PLUM_SOURCE`: `release` (the default) installs the latest release of
    `plum` with plumlang/setup-plum; `commit` builds it from source, at
    `PLUM_COMMIT`.
  - `PLUM_COMMIT`: the plumlang/plumlang commit to build with `commit`, a
    full SHA. Default: the one pinned in the workflows.

No secrets are needed: the workflows use the token GitHub gives each run.

Versions published with a `plum` that has no `plum doc` (before 2.5.0)
have no docs. Neither do versions whose docs plum 2.5.0 got wrong: it cuts
some signatures short, such as `weekday(days: int) -> int => (` for a
function whose body starts with a bracket, and `add-docs` and `validate`
refuse a signature whose brackets don't balance. Make the missing docs with
`plum` 2.6.0 or later, then open a pull request with the new `docs/` files:

```sh
python3 tools/orchard.py docs "$(command -v plum)"
python3 tools/orchard.py validate
```

## Contributing

Changes to the tools, workflows and documentation are welcome; see
[CONTRIBUTING.md](CONTRIBUTING.md). Packages are published through the
issue form, not by pull request.

## Licence

The code here is MIT and the documentation CC-BY-4.0, both with the
Plumlang trademarks exception; the index metadata (`index/`,
`search.json`) is CC0-1.0, free for anyone to mirror and build on. Each
package keeps its own licence. See [LICENSE](LICENSE) and
[NOTICE](NOTICE).

---

Orchard is an [Elixpo](https://elixpo.com) production, created by
Ayushman Bhattacharya, Subhro Koley and Rohan Hudati.
