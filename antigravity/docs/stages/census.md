# Which files of a repository belong to the check (`census`)

`census` walks a repository and sorts every file into a closed set of groups: the gold SQL and DDL that the configuration
names (`authored`), other files (`scanned`), tests, examples and fixtures (`fixture_default`), generated outputs, and files
that a pattern, their size or a link keeps out. It answers two questions: does an authored name also exist in a fixture, and
does the gold SQL refer to a relation that only a fixture defines? It opens no database and does not count for `report`.

## Running it

```text
python skills/semantic-crosscheck/scripts/sxc.py census --config crosscheck.toml --root .
```

- `--root DIR` is required and must be a plain folder, not a link.
- `--include-fixtures` puts tests, examples and fixtures into the main scan. Their names are then not compared:
  `census:name_collision` looks at generated files only.
- `exclude` in `[census]` of `crosscheck.toml` adds patterns.
- `--config`, `--out`, `--quiet` and `--universe` work as in every stage.

## Reading the result

- `census:scan` holds the number of files in each group.
- `census:name_collision` fails when a gold file or gold id, the data-rules file, or the DDL of `[verify.gold_lineage]` or
  one of its tables has the same name as a file in a test, example or generated folder: whoever looks the name up can take
  the wrong file. The console names both. The configuration file itself does not count.
- `census:reference_scope` never fails; a NOT PROVEN line counts the relations that gold SQL uses and only an excluded
  fixture defines.

`census/census.json` lists file names, sizes and SHA-256 digests without their folders. The names are found with patterns,
not with an SQL parser. A pass says only that no such name appears twice; it reads no data and does not check what a query
returns. The scan ends after 50,000 files and says so.
