# A bill of materials that is read through views

An entity in `crosscheck.toml` is one table or view. It has no filter for lines, and joins need a key of one column. Real
tables often have both: lines with validity dates or alternatives, and items that are numbered per plant. The way out is a
view: the owner of the tables writes the condition and the key once, and semantic-crosscheck reads the view like a table.

All names and values are invented.

| File | Content |
|---|---|
| `tables.sql` | `erp.item` with the key (plant, item number), `erp.bom` with validity dates and alternative lines, `erp.stock` |
| `views.sql` | `erp.v_item`, `erp.v_bom` and `erp.v_stock`: one key column, and only the lines that are used today |
| `crosscheck.toml` | the entities point to the views |
| `gold/*.sql` | the expected answers, computed from the tables and not from the views |

The gold SQL states the conditions once more. If it read the views as well, a view without its validity condition would
give the same wrong answer on both sides, and `verify` would pass.

The views have `security_invoker = true`: the rights of the role that reads them count. Without it a view reads with the
rights of its owner, and `doctor` names every such view as not proven.

## Run it

Use a throw-away database. As a superuser, create the two roles and the schemas from the repository root:

```bash
createdb -U postgres sxc_views_db
psql -U postgres -d sxc_views_db -v loader_role=sxc_loader -v check_role=sxc_check -v source_schema=erp -v output_schema=sxc_out -f docs/setup-roles.sql
```

Create the tables and the views as their owner, then run the stages with the check role (on a server with passwords, give
each command its role's password through `PGPASSWORD`):

```bash
psql -U sxc_loader -d sxc_views_db -v ON_ERROR_STOP=1 -f examples/bom-views/tables.sql -f examples/bom-views/views.sql
export SXC_PG_DSN=postgresql://sxc_check@localhost:5432/sxc_views_db
python skills/semantic-crosscheck/scripts/sxc.py doctor --config examples/bom-views/crosscheck.toml
python skills/semantic-crosscheck/scripts/sxc.py build --config examples/bom-views/crosscheck.toml
python skills/semantic-crosscheck/scripts/sxc.py reason --config examples/bom-views/crosscheck.toml
python skills/semantic-crosscheck/scripts/sxc.py cube --config examples/bom-views/crosscheck.toml
python skills/semantic-crosscheck/scripts/sxc.py verify --config examples/bom-views/crosscheck.toml
python skills/semantic-crosscheck/scripts/sxc.py report --config examples/bom-views/crosscheck.toml
```

Every stage exits 0. Results go to `examples/bom-views/.sxc/`.

## Two mistakes to try

- Remove the line with `valid_from` from `erp.v_bom` and create the view again. `build` still passes, because the lines are a
  correct hierarchy, only not the one of today. `verify` fails: Cube has extra rows in `explosion`, and the next step names
  `hierarchies.has_component`.
- Leave the plant out of the keys (`item_no AS item_key`, and the same in the other two views). `build` fails at
  `node_key:item`, because two plants use the same item numbers.
