-- semantic-crosscheck build: every statement this run executed, in order (generated from crosscheck.toml).
-- For review only: change crosscheck.toml and rerun `sxc.py build` instead of editing generated objects.
-- Statements with :name placeholders ran with bound parameters. A shape's sql_violation predicate is trusted
-- SQL copied from the configuration.

-- shapes (one transaction)

SELECT pg_advisory_xact_lock(hashtext(:key));  -- key = 'semantic-crosscheck build sxc_out'

CREATE OR REPLACE VIEW "sxc_out"."v_shape_child_exists" AS
SELECT t."parent_id", t."child_id", t."line_no"
FROM "sxc_demo"."bom_line" t
WHERE (t."child_id" IS NOT NULL AND NOT EXISTS (SELECT 1 FROM "sxc_demo"."part" c WHERE c."part_id" = t."child_id"));
COMMENT ON VIEW "sxc_out"."v_shape_child_exists" IS 'semantic-crosscheck shape view: shape child_exists, definition 21e0e9f87b0ffb7ec083194b5323c8f7bb74e9e2a25ceff413fd2e57024d1999';

CREATE OR REPLACE VIEW "sxc_out"."v_shape_qty_positive" AS
SELECT t."parent_id", t."child_id", t."line_no"
FROM "sxc_demo"."bom_line" t
WHERE (t."qty_per" IS NOT NULL AND NOT (t."qty_per" > 0));
COMMENT ON VIEW "sxc_out"."v_shape_qty_positive" IS 'semantic-crosscheck shape view: shape qty_positive, definition cf5b670788f1be66c3c10cc03cc6ccdb34c01505e42d3922ee1c99510fd053d4';

CREATE OR REPLACE VIEW "sxc_out"."v_shape_stock_nonnegative" AS
SELECT t."part_id", t."location_id"
FROM "sxc_demo"."stock" t
WHERE (t."qty" IS NOT NULL AND NOT (t."qty" >= 0));
COMMENT ON VIEW "sxc_out"."v_shape_stock_nonnegative" IS 'semantic-crosscheck shape view: shape stock_nonnegative, definition 70e5b66bded75522e42dce56aa442c84aabdc37b07674925aad4bf46202925bf';

CREATE OR REPLACE VIEW "sxc_out"."v_shape_open_le_total" AS
SELECT t."order_id"
FROM "sxc_demo"."sales_order" t
WHERE (
t.qty_open > t.qty_total
);
COMMENT ON VIEW "sxc_out"."v_shape_open_le_total" IS 'semantic-crosscheck shape view: shape open_le_total, definition 242be9d57915060b7d39e3c1445375586ac8abba9108a8e1a571e5a3bb7c4918';

-- hierarchy has_component (one transaction)

SELECT pg_advisory_xact_lock(hashtext(:key));  -- key = 'semantic-crosscheck build sxc_out'

DROP TABLE IF EXISTS pg_temp.sxc_edge;

CREATE TEMP TABLE pg_temp.sxc_edge AS
            SELECT "parent_id" AS parent, "child_id" AS child, sum("qty_per")::numeric AS q,
                   count(*) - count("qty_per") AS lines_without_q
            FROM "sxc_demo"."bom_line"
            WHERE "parent_id" IS NOT NULL AND "child_id" IS NOT NULL
            GROUP BY "parent_id", "child_id";

CREATE INDEX ON pg_temp.sxc_edge (parent);

ANALYZE pg_temp.sxc_edge;

SELECT count(*) FROM pg_temp.sxc_edge;

SELECT count(*) FROM "sxc_demo"."bom_line" WHERE "parent_id" IS NULL OR "child_id" IS NULL;

SELECT coalesce(sum(lines_without_q), 0) FROM pg_temp.sxc_edge;

SELECT count(*) FROM pg_temp.sxc_edge WHERE q IS NULL;

DROP TABLE IF EXISTS pg_temp.sxc_reach;

CREATE TEMP TABLE pg_temp.sxc_reach AS
            WITH RECURSIVE reach(a, d) AS (
              SELECT parent, child FROM pg_temp.sxc_edge
              UNION
              SELECT r.a, e.child FROM reach r JOIN pg_temp.sxc_edge e ON e.parent = r.d
            ) SELECT a, d FROM reach;

CREATE INDEX ON pg_temp.sxc_reach (a, d);

SELECT count(*) FROM pg_temp.sxc_reach WHERE a = d;

DROP TABLE IF EXISTS pg_temp.sxc_level;

DROP TABLE IF EXISTS pg_temp.sxc_next;

DROP TABLE IF EXISTS pg_temp.sxc_acc;

DROP TABLE IF EXISTS pg_temp.sxc_closure_new;

CREATE TEMP TABLE pg_temp.sxc_level AS
            SELECT parent AS ancestor, child AS descendant, 1 AS depth, 1::numeric AS paths, q AS qty FROM pg_temp.sxc_edge;

CREATE TEMP TABLE pg_temp.sxc_acc AS TABLE pg_temp.sxc_level;

SELECT count(*) FROM pg_temp.sxc_level;

DROP TABLE IF EXISTS pg_temp.sxc_next;

CREATE TEMP TABLE pg_temp.sxc_next AS
                SELECT l.ancestor, e.child AS descendant, l.depth + 1 AS depth, sum(l.paths) AS paths, sum(l.qty * e.q) AS qty
                FROM pg_temp.sxc_level l JOIN pg_temp.sxc_edge e ON e.parent = l.descendant
                GROUP BY l.ancestor, e.child, l.depth;

INSERT INTO pg_temp.sxc_acc SELECT * FROM pg_temp.sxc_next;

DROP TABLE pg_temp.sxc_level;

ALTER TABLE pg_temp.sxc_next RENAME TO sxc_level;

SELECT count(*) FROM pg_temp.sxc_level;

DROP TABLE IF EXISTS pg_temp.sxc_next;

CREATE TEMP TABLE pg_temp.sxc_next AS
                SELECT l.ancestor, e.child AS descendant, l.depth + 1 AS depth, sum(l.paths) AS paths, sum(l.qty * e.q) AS qty
                FROM pg_temp.sxc_level l JOIN pg_temp.sxc_edge e ON e.parent = l.descendant
                GROUP BY l.ancestor, e.child, l.depth;

INSERT INTO pg_temp.sxc_acc SELECT * FROM pg_temp.sxc_next;

DROP TABLE pg_temp.sxc_level;

ALTER TABLE pg_temp.sxc_next RENAME TO sxc_level;

SELECT count(*) FROM pg_temp.sxc_level;

CREATE TEMP TABLE pg_temp.sxc_closure_new AS
            SELECT ancestor, descendant, min(depth) AS min_depth, max(depth) AS max_depth,
                   sum(paths) AS path_count, sum(qty) AS qty
            FROM pg_temp.sxc_acc GROUP BY ancestor, descendant;

ALTER TABLE pg_temp.sxc_closure_new ADD PRIMARY KEY (ancestor, descendant);

SELECT max_depth, count(*) FROM pg_temp.sxc_closure_new GROUP BY max_depth ORDER BY max_depth;

SELECT count(*) FROM pg_temp.sxc_closure_new;

SELECT coalesce(sum(path_count), 0) FROM pg_temp.sxc_closure_new;

SELECT count(*) FROM pg_temp.sxc_closure_new WHERE path_count > 1;

SELECT coalesce(max(max_depth), 0) FROM pg_temp.sxc_closure_new;

CREATE TABLE sxc_out.has_component_closure (LIKE pg_temp.sxc_closure_new INCLUDING DEFAULTS);

ALTER TABLE sxc_out.has_component_closure ADD PRIMARY KEY (ancestor, descendant);

CREATE INDEX ON sxc_out.has_component_closure (descendant);

COMMENT ON TABLE "sxc_out"."has_component_closure" IS 'semantic-crosscheck closure table: hierarchy has_component, definition 391bd4b3bf84ea1be1b486b791b39be9d36a08346b2be542f762baaadc144f74';

WITH m AS (
              MERGE INTO sxc_out.has_component_closure t
              USING pg_temp.sxc_closure_new s ON t.ancestor = s.ancestor AND t.descendant = s.descendant
              WHEN MATCHED AND (t.min_depth, t.max_depth, t.path_count, t.qty)
                   IS DISTINCT FROM (s.min_depth, s.max_depth, s.path_count, s.qty) THEN
                UPDATE SET min_depth = s.min_depth, max_depth = s.max_depth, path_count = s.path_count, qty = s.qty
              WHEN NOT MATCHED BY TARGET THEN
                INSERT (ancestor, descendant, min_depth, max_depth, path_count, qty)
                VALUES (s.ancestor, s.descendant, s.min_depth, s.max_depth, s.path_count, s.qty)
              WHEN NOT MATCHED BY SOURCE THEN DELETE
              RETURNING merge_action() AS action
            ) SELECT action, count(*) FROM m GROUP BY action;

SELECT (SELECT count(*) FROM (SELECT ancestor, descendant, min_depth, max_depth, path_count, qty FROM sxc_out.has_component_closure EXCEPT ALL SELECT ancestor, descendant, min_depth, max_depth, path_count, qty FROM pg_temp.sxc_closure_new) a)
                                   + (SELECT count(*) FROM (SELECT ancestor, descendant, min_depth, max_depth, path_count, qty FROM pg_temp.sxc_closure_new EXCEPT ALL SELECT ancestor, descendant, min_depth, max_depth, path_count, qty FROM sxc_out.has_component_closure) b);

ANALYZE sxc_out.has_component_closure;
