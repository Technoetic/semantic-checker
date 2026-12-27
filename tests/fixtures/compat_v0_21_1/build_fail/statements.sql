-- statement 1
SELECT c.oid IS NOT NULL AS found, has_schema_privilege(n.oid, 'USAGE') AS usage,
       c.oid IS NOT NULL AND has_table_privilege(c.oid, 'SELECT') AS readable,
       coalesce((SELECT array_agg(a.attname::text) FROM pg_attribute a
                 WHERE a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped), '{}') AS columns
FROM pg_namespace n
LEFT JOIN pg_class c ON c.relnamespace = n.oid AND c.relname = :t AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
WHERE n.nspname = :s
-- params {"s": "sxc_demo", "t": "bom_line"}
-- statement 2
SELECT c.oid IS NOT NULL AS found, has_schema_privilege(n.oid, 'USAGE') AS usage,
       c.oid IS NOT NULL AND has_table_privilege(c.oid, 'SELECT') AS readable,
       coalesce((SELECT array_agg(a.attname::text) FROM pg_attribute a
                 WHERE a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped), '{}') AS columns
FROM pg_namespace n
LEFT JOIN pg_class c ON c.relnamespace = n.oid AND c.relname = :t AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
WHERE n.nspname = :s
-- params {"s": "sxc_demo", "t": "part"}
-- statement 3
SELECT c.oid IS NOT NULL AS found, has_schema_privilege(n.oid, 'USAGE') AS usage,
       c.oid IS NOT NULL AND has_table_privilege(c.oid, 'SELECT') AS readable,
       coalesce((SELECT array_agg(a.attname::text) FROM pg_attribute a
                 WHERE a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped), '{}') AS columns
FROM pg_namespace n
LEFT JOIN pg_class c ON c.relnamespace = n.oid AND c.relname = :t AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
WHERE n.nspname = :s
-- params {"s": "sxc_demo", "t": "stock"}
-- statement 4
SELECT c.oid IS NOT NULL AS found, has_schema_privilege(n.oid, 'USAGE') AS usage,
       c.oid IS NOT NULL AND has_table_privilege(c.oid, 'SELECT') AS readable,
       coalesce((SELECT array_agg(a.attname::text) FROM pg_attribute a
                 WHERE a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped), '{}') AS columns
FROM pg_namespace n
LEFT JOIN pg_class c ON c.relnamespace = n.oid AND c.relname = :t AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
WHERE n.nspname = :s
-- params {"s": "sxc_demo", "t": "sales_order"}
-- statement 5
BEGIN TRANSACTION READ ONLY
-- params {}
-- statement 6
SET LOCAL statement_timeout = 120000
-- params {}
-- statement 7
SELECT EXISTS (SELECT 1 FROM "sxc_demo"."part")
-- params {}
-- statement 8
SELECT EXISTS (SELECT 1 FROM "sxc_demo"."bom_line")
-- params {}
-- statement 9
SELECT EXISTS (SELECT 1 FROM "sxc_demo"."sales_order")
-- params {}
-- statement 10
SELECT EXISTS (SELECT 1 FROM "sxc_demo"."stock")
-- params {}
-- statement 11
ROLLBACK
-- params {}
-- statement 12
SELECT current_user
-- params {}
-- statement 13
SELECT 1 FROM pg_namespace WHERE nspname = :s
-- params {"s": "sxc_out"}
-- statement 14
SELECT has_schema_privilege(CAST(:s AS text), 'USAGE'), has_schema_privilege(CAST(:s AS text), 'CREATE')
-- params {"s": "sxc_out"}
-- statement 15
BEGIN
-- params {}
-- statement 16
SET LOCAL statement_timeout = 120000
-- params {}
-- statement 17
SELECT pg_advisory_xact_lock(hashtext(:key))
-- params {"key": "semantic-crosscheck build sxc_out"}
-- statement 18
SAVEPOINT sxc_shape
-- params {}
-- statement 19
CREATE OR REPLACE VIEW "sxc_out"."v_shape_child_exists" AS
SELECT t."parent_id", t."child_id", t."line_no"
FROM "sxc_demo"."bom_line" t
WHERE (t."child_id" IS NOT NULL AND NOT EXISTS (SELECT 1 FROM "sxc_demo"."part" c WHERE c."part_id" = t."child_id"))
-- params {}
-- statement 20
RELEASE SAVEPOINT sxc_shape
-- params {}
-- statement 21
SAVEPOINT sxc_shape
-- params {}
-- statement 22
SELECT count(*) FROM "sxc_out"."v_shape_child_exists"
-- params {}
-- statement 23
RELEASE SAVEPOINT sxc_shape
-- params {}
-- statement 24
SAVEPOINT sxc_shape
-- params {}
-- statement 25
CREATE OR REPLACE VIEW "sxc_out"."v_shape_qty_positive" AS
SELECT t."parent_id", t."child_id", t."line_no"
FROM "sxc_demo"."bom_line" t
WHERE (t."qty_per" IS NOT NULL AND NOT (t."qty_per" > 0))
-- params {}
-- statement 26
RELEASE SAVEPOINT sxc_shape
-- params {}
-- statement 27
SAVEPOINT sxc_shape
-- params {}
-- statement 28
SELECT count(*) FROM "sxc_out"."v_shape_qty_positive"
-- params {}
-- statement 29
RELEASE SAVEPOINT sxc_shape
-- params {}
-- statement 30
SAVEPOINT sxc_shape
-- params {}
-- statement 31
CREATE OR REPLACE VIEW "sxc_out"."v_shape_stock_nonnegative" AS
SELECT t."part_id", t."location_id"
FROM "sxc_demo"."stock" t
WHERE (t."qty" IS NOT NULL AND NOT (t."qty" >= 0))
-- params {}
-- statement 32
RELEASE SAVEPOINT sxc_shape
-- params {}
-- statement 33
SAVEPOINT sxc_shape
-- params {}
-- statement 34
SELECT count(*) FROM "sxc_out"."v_shape_stock_nonnegative"
-- params {}
-- statement 35
RELEASE SAVEPOINT sxc_shape
-- params {}
-- statement 36
SAVEPOINT sxc_shape
-- params {}
-- statement 37
CREATE OR REPLACE VIEW "sxc_out"."v_shape_open_le_total" AS
SELECT t."order_id"
FROM "sxc_demo"."sales_order" t
WHERE (
t.qty_open > t.qty_total
)
-- params {}
-- statement 38
RELEASE SAVEPOINT sxc_shape
-- params {}
-- statement 39
SAVEPOINT sxc_shape
-- params {}
-- statement 40
SELECT count(*) FROM "sxc_out"."v_shape_open_le_total"
-- params {}
-- statement 41
RELEASE SAVEPOINT sxc_shape
-- params {}
-- statement 42
COMMIT
-- params {}
-- statement 43
BEGIN
-- params {}
-- statement 44
SET LOCAL statement_timeout = 120000
-- params {}
-- statement 45
SELECT pg_advisory_xact_lock(hashtext(:key))
-- params {"key": "semantic-crosscheck build sxc_out"}
-- statement 46
DROP TABLE IF EXISTS sxc_edge
-- params {}
-- statement 47
CREATE TEMP TABLE sxc_edge AS
            SELECT "parent_id" AS parent, "child_id" AS child, sum("qty_per")::numeric AS q
            FROM "sxc_demo"."bom_line"
            WHERE "parent_id" IS NOT NULL AND "child_id" IS NOT NULL
            GROUP BY "parent_id", "child_id"
-- params {}
-- statement 48
CREATE INDEX ON sxc_edge (parent)
-- params {}
-- statement 49
ANALYZE sxc_edge
-- params {}
-- statement 50
SELECT count(*) FROM sxc_edge
-- params {}
-- statement 51
SELECT count(*) FROM "sxc_demo"."bom_line" WHERE "parent_id" IS NULL OR "child_id" IS NULL
-- params {}
-- statement 52
SELECT count(*) FROM sxc_edge WHERE q IS NULL
-- params {}
-- statement 53
DROP TABLE IF EXISTS sxc_reach
-- params {}
-- statement 54
CREATE TEMP TABLE sxc_reach AS
            WITH RECURSIVE reach(a, d) AS (
              SELECT parent, child FROM sxc_edge
              UNION
              SELECT r.a, e.child FROM reach r JOIN sxc_edge e ON e.parent = r.d
            ) SELECT a, d FROM reach
-- params {}
-- statement 55
CREATE INDEX ON sxc_reach (a, d)
-- params {}
-- statement 56
SELECT count(*) FROM sxc_reach WHERE a = d
-- params {}
-- statement 57
DROP TABLE IF EXISTS sxc_out.has_component_cycles
-- params {}
-- statement 58
DROP TABLE IF EXISTS sxc_level
-- params {}
-- statement 59
DROP TABLE IF EXISTS sxc_next
-- params {}
-- statement 60
DROP TABLE IF EXISTS sxc_acc
-- params {}
-- statement 61
DROP TABLE IF EXISTS sxc_closure_new
-- params {}
-- statement 62
CREATE TEMP TABLE sxc_level AS
            SELECT parent AS ancestor, child AS descendant, 1 AS depth, 1::numeric AS paths, q AS qty FROM sxc_edge
-- params {}
-- statement 63
CREATE TEMP TABLE sxc_acc AS TABLE sxc_level
-- params {}
-- statement 64
SELECT count(*) FROM sxc_level
-- params {}
-- statement 65
DROP TABLE IF EXISTS sxc_next
-- params {}
-- statement 66
CREATE TEMP TABLE sxc_next AS
                SELECT l.ancestor, e.child AS descendant, l.depth + 1 AS depth, sum(l.paths) AS paths, sum(l.qty * e.q) AS qty
                FROM sxc_level l JOIN sxc_edge e ON e.parent = l.descendant
                GROUP BY l.ancestor, e.child, l.depth
-- params {}
-- statement 67
INSERT INTO sxc_acc SELECT * FROM sxc_next
-- params {}
-- statement 68
DROP TABLE sxc_level
-- params {}
-- statement 69
ALTER TABLE sxc_next RENAME TO sxc_level
-- params {}
-- statement 70
SELECT count(*) FROM sxc_level
-- params {}
-- statement 71
DROP TABLE IF EXISTS sxc_next
-- params {}
-- statement 72
CREATE TEMP TABLE sxc_next AS
                SELECT l.ancestor, e.child AS descendant, l.depth + 1 AS depth, sum(l.paths) AS paths, sum(l.qty * e.q) AS qty
                FROM sxc_level l JOIN sxc_edge e ON e.parent = l.descendant
                GROUP BY l.ancestor, e.child, l.depth
-- params {}
-- statement 73
INSERT INTO sxc_acc SELECT * FROM sxc_next
-- params {}
-- statement 74
DROP TABLE sxc_level
-- params {}
-- statement 75
ALTER TABLE sxc_next RENAME TO sxc_level
-- params {}
-- statement 76
SELECT count(*) FROM sxc_level
-- params {}
-- statement 77
CREATE TEMP TABLE sxc_closure_new AS
            SELECT ancestor, descendant, min(depth) AS min_depth, max(depth) AS max_depth,
                   sum(paths) AS path_count, sum(qty) AS qty
            FROM sxc_acc GROUP BY ancestor, descendant
-- params {}
-- statement 78
ALTER TABLE sxc_closure_new ADD PRIMARY KEY (ancestor, descendant)
-- params {}
-- statement 79
SELECT max_depth, count(*) FROM sxc_closure_new GROUP BY max_depth ORDER BY max_depth
-- params {}
-- statement 80
SELECT count(*) FROM sxc_closure_new
-- params {}
-- statement 81
SELECT coalesce(sum(path_count), 0) FROM sxc_closure_new
-- params {}
-- statement 82
SELECT count(*) FROM sxc_closure_new WHERE path_count > 1
-- params {}
-- statement 83
SELECT coalesce(max(max_depth), 0) FROM sxc_closure_new
-- params {}
-- statement 84
SELECT to_regclass(:t) IS NOT NULL
-- params {"t": "sxc_out.has_component_closure"}
-- statement 85
WITH m AS (
              MERGE INTO sxc_out.has_component_closure t
              USING sxc_closure_new s ON t.ancestor = s.ancestor AND t.descendant = s.descendant
              WHEN MATCHED AND (t.min_depth, t.max_depth, t.path_count, t.qty)
                   IS DISTINCT FROM (s.min_depth, s.max_depth, s.path_count, s.qty) THEN
                UPDATE SET min_depth = s.min_depth, max_depth = s.max_depth, path_count = s.path_count, qty = s.qty
              WHEN NOT MATCHED BY TARGET THEN
                INSERT (ancestor, descendant, min_depth, max_depth, path_count, qty)
                VALUES (s.ancestor, s.descendant, s.min_depth, s.max_depth, s.path_count, s.qty)
              WHEN NOT MATCHED BY SOURCE THEN DELETE
              RETURNING merge_action() AS action
            ) SELECT action, count(*) FROM m GROUP BY action
-- params {}
-- statement 86
SELECT (SELECT count(*) FROM (SELECT ancestor, descendant, min_depth, max_depth, path_count, qty FROM sxc_out.has_component_closure EXCEPT ALL SELECT ancestor, descendant, min_depth, max_depth, path_count, qty FROM sxc_closure_new) a)
                                   + (SELECT count(*) FROM (SELECT ancestor, descendant, min_depth, max_depth, path_count, qty FROM sxc_closure_new EXCEPT ALL SELECT ancestor, descendant, min_depth, max_depth, path_count, qty FROM sxc_out.has_component_closure) b)
-- params {}
-- statement 87
ANALYZE sxc_out.has_component_closure
-- params {}
-- statement 88
COMMIT
-- params {}
