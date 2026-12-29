# Contributing

Thank you for helping. semantic-crosscheck is a verification harness, so a change is only as good as the evidence
that it still catches what it should.

## Development setup

- Python 3.11 or later: `python -m pip install -r requirements/reason.txt -r requirements/witness.txt` (each
  includes `requirements/core.txt`).
- Unit tests: `python -m unittest discover -s tests -v`. `requirements/core.txt` runs the core unit suite; tests
  that need optional packages (`requirements/witness.txt` for `z3-solver`, `requirements/sql-structure.txt` for
  `pglast`, or `requirements/reason.txt` for `owlready2`, `pySHACL` and `rdflib`) skip when those packages are
  missing unless `SXC_TEST_FULLSTACK=1` is set. The CI unit job installs `core.txt`, `witness.txt` and
  `sql-structure.txt`.
- Integration tests need a throw-away PostgreSQL 17 server and a superuser DSN in `SXC_TEST_ADMIN_DSN`.
  They create and drop databases and roles whose names end in a token of the test run, so two runs can use one
  server at the same time. A run that is killed leaves names that end in `_r` and six hexadecimal digits.
  OWL tests need Java 11 or later (`SXC_JAVA` or `java` on `PATH`); Cube tests need an adapter installed with
  `sxc.py cube-install`
  (`SXC_CUBE_HOME` when it is not in the default location). The actual Jena SHACL tests need an Apache Jena
  distribution in `SXC_JENA_HOME` and a Java 21 runtime in `SXC_JAVA`; the pinned W3C suite test also needs
  `SXC_W3C_SHACL_SUITE` (see `docs/shacl-corpus.md`). The full integration suite also needs
  `SXC_TEST_ROBOT_JAR` set to the verified ROBOT 1.9.11 JAR used in the workflow. Set that variable and
  run `python -m unittest discover -s tests -p test_robot_cli.py` with the reason dependencies to exercise
  the diff, profile and SPARQL adapters separately.
- Set `SXC_TEST_TIME_SCALE` to a number from 1 to 10 (default 1) on a slow or busy machine: it multiplies the time
  limits of the tests. Tests that need a symbolic link are skipped where the account may not create one, which is
  usual on Windows without Developer Mode.

## Folders

```text
semantic-crosscheck/
├── .agents/          marketplace entry for Codex
├── .claude-plugin/   manifests for Claude Code
├── .codex-plugin/    manifest for Codex
├── .githooks/        pre-commit and pre-push
├── .github/          workflows and Dependabot
├── antigravity/      package for Antigravity CLI (agy), built from the other folders
├── commands/         slash commands for Claude Code, one page each
├── demo/             configuration and gold SQL of the synthetic BOM demo
├── docs/             guides, design contract, reference (cli, results, check-ids), release notes
├── examples/         counterexamples, expected rows, data rules, check-model, optional diagnostics
├── requirements/     pinned Python dependencies and their lock files
├── skills/           shared skill, Python engine (sxc.py), adapters for Cube and shacl-engine
├── tests/            unit tests, document tests, integration tests with PostgreSQL 17
├── tools/            release ZIP, Antigravity package, document checks, leak scan
├── .gitattributes
├── .gitignore
├── .sqruff
├── CHANGELOG.md
├── CONTRIBUTING.md
├── LICENSE
├── README.en.md
├── README.md
├── SECURITY.md
└── THIRD_PARTY.md
```

## Rules for changes

- Results and console output carry counts and ids only: never row values, secrets or local paths. The console has two
  exceptions: the `result.json` that the stage has just written, and commands and hints that name the interpreter, files
  of the plugin or a Cube folder given with `--home`. A result file holds placeholders for the interpreter and the
  plugin, and the Cube folder only as the user typed it.
- Fail closed: a check that could not run is `not_run`, never `pass`; anything a run cannot prove goes to
  `not_proven`.
- An optional stage says in a `NOT PROVEN` line what its pass does not show, and has a row in the table of optional
  stages in `docs/reference/cli.md`: what it reads, which mistake of a user it can find, what it needs.
  `tests/test_optional_passes.py` checks both.
- Every fix of a false pass comes with a test that fails without the fix.
- Keep `docs/design.md`, `README.md`, the pages in `docs/` (also those of the stages without a command of their own, which
  `commands/xc-dev.md` links), `SKILL.md`, `commands/` and `references/` in step with the code; `tests/test_packaging.py`
  and the docs tests check part of that. A new stage gets a page below `docs/stages/` and a row in `commands/xc-dev.md`,
  not a command.
- Use synthetic data only (the demo vocabulary: part, bom_line, sales_order, stock).
- Helpers of `tests/pgfixture.py` keep tests independent of the machine and of other runs: take a time limit from
  `pgfixture.limit(seconds)`, create a symbolic link with `pgfixture.symlink(target, link)`, and write databases and
  roles into SQL as `fx.name`, `fx.owner` and `fx.check` of the fixture or as `pgfixture.run_name(name)`.

## Dependency updates

- Python: change the version in `requirements/<name>.txt` and in the table of `THIRD_PARTY.md`, then run
  `python tools/lock_requirements.py update`. It needs uv in the version that the tool names and rewrites the lock
  files `requirements/<name>.lock.txt`, from which CI installs with `pip install --require-hashes`. When an indirect
  package is new or gone there, change the table "Pulled in by" of `THIRD_PARTY.md` too, and for `core.lock.txt` the
  names in `tests/test_lock_requirements.py`. The tests read the versions from `requirements/`;
  `git grep -nF <old version>` finds the documents that name one. Three packages need more:
  - `pglast`: change `PGLAST_VERSION` in `sql_structure.py` too, because the program refuses every other version. It
    also refuses a version that parses the SQL of another PostgreSQL than 17;
  - `shacl` and `purrdf`: what they support was counted with one version. Run `shacl-corpus --shacl12-suite` again and
    correct the version and the counts in `tests/test_v0540_shacl12_semops_robot.py` and `docs/shacl-corpus.md`, for
    `purrdf` also `PINNED_VERSION` in `purrdf_shacl.py` and its test.
- npm: run `npm update <package> --package-lock-only --ignore-scripts` in the adapter folder, then
  `python tools/check_npm_advisories.py`. It compares the advisories known for both lock files with the reviewed
  list `tools/npm-advisories.json`: write a reason for a new one and delete an entry that no longer applies. When the
  number of entries changes, change it in `THIRD_PARTY.md` ("Known npm advisories") too. A changed Cube lock file makes
  an installed adapter outdated, so run `sxc.py cube-install` before the Cube tests. When `npm update` changes nothing
  because a parent package pins the old version, add the new version to `overrides` in the `package.json` of the
  adapter, run the command again and write the reason into `THIRD_PARTY.md`.
- npm, a direct package (it stands under `dependencies` in the `package.json` of the adapter with an exact version, so
  `npm update` leaves it alone): run
  `npm install <package>@<version> --save-exact --package-lock-only --ignore-scripts`, then the comparison above, and
  change its row in `THIRD_PARTY.md`.
- Cube (`@cubejs-backend/*`) is an update of its own: the version also stands in `config.CUBE_VERSION`,
  `native-sha256.json` (with new sizes and hashes), `overrides`, `THIRD_PARTY.md`, the tests and the documents.
- PostgreSQL image: the integration job names `postgres:17` with a digest, so a new minor version arrives only with
  a commit. Take the digest under the heading `postgres:17` of `repos/postgres/remote/17.md` in the GitHub repository
  docker-library/repo-info and write the version and the date of the list into the comment above it.
- `antigravity/` holds a copy of these files, and a required check compares both sides. Run
  `python tools/build_antigravity_package.py build` after every change and commit the result with it.
- Dependabot opens security pull requests only. `.github/dependabot.yml` names each folder together with its copy,
  so that one pull request changes both. These cases need a hand edit on the branch of the pull request
  (`gh pr checkout <number>`, edit, `python tools/build_antigravity_package.py build`, commit and push):
  - it changed the root folder only: the build command alone repairs that;
  - it changed the copy under `antigravity/` only: make the same change in the root folder first, because the build
    command would undo it;
  - it left a lock file of `requirements/` behind (`python tools/lock_requirements.py check` names the difference): run
    `python tools/lock_requirements.py update`. It takes the versions from `requirements/<name>.txt`, so correct that
    file first when it is the one with the old version. For a package that only the lock files name, add `--upgrade`,
    which moves the other indirect packages to their newest versions too;
  - it updates a direct package, Python or npm: change its row in `THIRD_PARTY.md`;
  - a document names the old version (`git grep -nF <old version>`): correct it, except in `CHANGELOG.md`,
    `docs/releases/` and measurements with a date;
  - an indirect Python package is new or gone: change the table "Pulled in by", as above;
  - it updates a package that `tools/npm-advisories.json` names: delete or correct the entry, and correct the number of
    entries in `THIRD_PARTY.md`, "Known npm advisories";
  - it updates a package that stands under `overrides` in the `package.json` of the Cube adapter: write the new version
    there too;
  - it updates `pglast`: change `PGLAST_VERSION` too;
  - it updates `shacl` or `purrdf`: count again, as above.

  A pull request for Cube is not completed this way; close it and make the update as described above.

The Dependabot part was tested in a local clone on 2026-12-27, not on GitHub. The same npm update in both folders
passed the package comparison and the leak scan. An update of the root folder alone failed the comparison and passed
after the build command. On 2026-12-29 eleven changes were made in a clone, first one at a time and then all together: a
higher version for each direct Python package except `shacl` and `purrdf`, for `express` and for `shacl-engine`, and one
entry less in the advisory list. The versions were made up. With the edits named here the tests that read them passed
each time, and with all changes together every test that needs no database. Nothing was installed for that, so a test
that reads the installed version could not fail. In a second pass copies of the eight installed Python packages, with
only the version text changed, stood in for the new versions, and the tests that use these packages passed, without
those that need Jena or the W3C suite. What a real new version does differently was not tested. Whether GitHub opens
such a pull request has to be seen at the next security update.

## Before you push

- Enable the hooks: `git config core.hooksPath .githooks`. pre-commit scans staged files and pre-push scans
  the history with `tools/leak_scan.py` (secrets, e-mail addresses outside `tools/leak-allow.txt`, and an
  optional private deny-list named by `SXC_DENYLIST`). Keep the deny-list outside the repository. Set
  `SXC_DENYLIST=none` when you have none on purpose.
- Commit with an address listed in `tools/leak-allow.txt` or a GitHub noreply address. CI scans the working tree and
  the full history of its clone with the general patterns and the public allowlist.

## Releases

- After v0.68.0, at most one release a week. Collect changes on branches and publish them together, so that a user who
  pins a tag does not have to follow several versions a day. A fix for a vulnerability or for a false pass may be
  published at once; its release note says which of the two it is.
- A release is one pull request: the version in `semantic_crosscheck/__init__.py`, in the plugin manifests and in the
  pages with commands and links for it (`README.md`, `README.en.md`, `SECURITY.md`, `docs/install.md`,
  `docs/evidence.md`, `docs/antigravity.md`, `docs/paired-release.md`), the entry in `CHANGELOG.md`,
  `docs/releases/v<version>.md`, and the copy for Antigravity (`python tools/build_antigravity_package.py build`). Merge
  it when its branch is up to date and `Tests` passed.
- When `Tests` passed on `main` too, start the workflow `prepare-release.yml` with the tag, the commit of `main`, the
  number of the pull request and the two run numbers: it checks them and creates the tag, whose own `Tests` run it
  starts. When that run passed, start `publish-release.yml` with the same values and the number of that run: it
  builds the archive from the tag, publishes it and checks the downloaded files. Nothing is uploaded by hand, and
  `main` must not move in between.

## Reporting security issues

See [SECURITY.md](SECURITY.md); do not open a public issue for a vulnerability.
