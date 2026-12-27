# check-model example

A small Cube model written by hand (YAML, JavaScript and a view), two gold SQL files and the mapping between them, for
the invented tables that the stage `demo` loads into the schema `sxc_demo`. The format of `cube-check.toml` and the
meaning of each check are described in [docs/check-model.md](../../docs/check-model.md).

Load the demo data with the stage `demo` (`--config demo/crosscheck.toml`), let `SXC_PG_DSN` name the read-only role and
install the Cube adapter once (`cube-install`), as described in the [command reference](../../docs/reference/cli.md). Then:

```bash
python skills/semantic-crosscheck/scripts/sxc.py check-model --config examples/check-model/cube-check.toml
```

Every check passes. To see a failure, remove `'SUB'` from `on_hand` in `model/parts.yml` and run it again: the output
names `stock.on_hand` with file and line, and says that Cube is lower in all rows that differ.
