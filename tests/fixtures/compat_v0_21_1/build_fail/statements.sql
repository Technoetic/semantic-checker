-- statement 1
SELECT c.oid IS NOT NULL AS found, has_schema_privilege(n.oid, 'USAGE') AS usage,
       c.oid IS NOT NULL AND has_table_privilege(c.oid, 'SELECT') AS readable,
       coalesce((SELECT array_agg(a.attname::text) FROM pg_attribute a
                 WHERE a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped), '{}') AS columns
FROM pg_namespace n
LEFT JOIN pg_class c ON c.relnamespace = n.oid AND c.relname = :t AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
WHERE n.nspname = :s
-- params {"s": "sxc_demo", "t": "part"}
-- statement 2
SELECT c.oid IS NOT NULL AS found, has_schema_privilege(n.oid, 'USAGE') AS usage,
       c.oid IS NOT NULL AND has_table_privilege(c.oid, 'SELECT') AS readable,
       coalesce((SELECT array_agg(a.attname::text) FROM pg_attribute a
                 WHERE a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped), '{}') AS columns
FROM pg_namespace n
LEFT JOIN pg_class c ON c.relnamespace = n.oid AND c.relname = :t AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
WHERE n.nspname = :s
-- params {"s": "sxc_demo", "t": "bom_line"}
-- statement 3
SELECT c.oid IS NOT NULL AS found, has_schema_privilege(n.oid, 'USAGE') AS usage,
       c.oid IS NOT NULL AND has_table_privilege(c.oid, 'SELECT') AS readable,
       coalesce((SELECT array_agg(a.attname::text) FROM pg_attribute a
                 WHERE a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped), '{}') AS columns
FROM pg_namespace n
LEFT JOIN pg_class c ON c.relnamespace = n.oid AND c.relname = :t AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
WHERE n.nspname = :s
-- params {"s": "sxc_demo", "t": "sales_order"}
-- statement 4
SELECT c.oid IS NOT NULL AS found, has_schema_privilege(n.oid, 'USAGE') AS usage,
       c.oid IS NOT NULL AND has_table_privilege(c.oid, 'SELECT') AS readable,
       coalesce((SELECT array_agg(a.attname::text) FROM pg_attribute a
                 WHERE a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped), '{}') AS columns
FROM pg_namespace n
LEFT JOIN pg_class c ON c.relnamespace = n.oid AND c.relname = :t AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
WHERE n.nspname = :s
-- params {"s": "sxc_demo", "t": "stock"}
-- statement 5
SELECT CAST(c.relname AS text), CAST(c.relkind AS text), format('%I.%I', n.nspname, c.relname),
       coalesce(obj_description(c.oid, 'pg_class'), '')
FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = :s AND c.relname = ANY(CAST(:names AS text[])) ORDER BY c.relname
-- params {"names": ["has_component_closure", "has_component_cycles", "v_shape_child_exists", "v_shape_open_le_total", "v_shape_qty_positive", "v_shape_stock_nonnegative"], "s": "sxc_out"}
-- statement 6
BEGIN TRANSACTION READ ONLY
-- params {}
-- statement 7
SET LOCAL statement_timeout = 120000
-- params {}
-- statement 8
SAVEPOINT sxc_shape
-- params {}
-- statement 9
EXPLAIN SELECT sum(t."qty_open") FROM "sxc_demo"."sales_order" t
-- params {}
-- statement 10
RELEASE SAVEPOINT sxc_shape
-- params {}
-- statement 11
SAVEPOINT sxc_shape
-- params {}
-- statement 12
EXPLAIN SELECT 1 FROM "sxc_demo"."part" n, "sxc_demo"."sales_order" t WHERE n."part_id" = t."part_id"
-- params {}
-- statement 13
RELEASE SAVEPOINT sxc_shape
-- params {}
-- statement 14
SAVEPOINT sxc_shape
-- params {}
-- statement 15
EXPLAIN SELECT sum(t."qty") FROM "sxc_demo"."stock" t
-- params {}
-- statement 16
RELEASE SAVEPOINT sxc_shape
-- params {}
-- statement 17
SAVEPOINT sxc_shape
-- params {}
-- statement 18
EXPLAIN SELECT 1 FROM "sxc_demo"."part" n, "sxc_demo"."stock" t WHERE n."part_id" = t."part_id"
-- params {}
-- statement 19
RELEASE SAVEPOINT sxc_shape
-- params {}
-- statement 20
ROLLBACK
-- params {}
-- statement 21
BEGIN TRANSACTION READ ONLY
-- params {}
-- statement 22
SET LOCAL statement_timeout = 120000
-- params {}
-- statement 23
SAVEPOINT sxc_shape
-- params {}
-- statement 24
EXPLAIN SELECT t."status" FROM "sxc_demo"."sales_order" t WHERE t."part_id" IS NOT NULL AND t."status" IN ('FIRM')
-- params {}
-- statement 25
RELEASE SAVEPOINT sxc_shape
-- params {}
-- statement 26
SAVEPOINT sxc_shape
-- params {}
-- statement 27
EXPLAIN SELECT t."location_id" FROM "sxc_demo"."stock" t WHERE t."part_id" IS NOT NULL AND upper(btrim(t."location_id")) IN ('MAIN', 'SUB')
-- params {}
-- statement 28
RELEASE SAVEPOINT sxc_shape
-- params {}
-- statement 29
SAVEPOINT sxc_shape
-- params {}
-- statement 30
EXPLAIN SELECT t."location_id" FROM "sxc_demo"."stock" t WHERE t."part_id" IS NOT NULL AND upper(btrim(t."location_id")) IN ('CONSIGN')
-- params {}
-- statement 31
RELEASE SAVEPOINT sxc_shape
-- params {}
-- statement 32
ROLLBACK
-- params {}
-- statement 33
BEGIN TRANSACTION READ ONLY
-- params {}
-- statement 34
SET LOCAL statement_timeout = 120000
-- params {}
-- statement 35
SELECT EXISTS (SELECT 1 FROM "sxc_demo"."part")
-- params {}
-- statement 36
SELECT EXISTS (SELECT 1 FROM "sxc_demo"."bom_line")
-- params {}
-- statement 37
SELECT EXISTS (SELECT 1 FROM "sxc_demo"."sales_order")
-- params {}
-- statement 38
SELECT EXISTS (SELECT 1 FROM "sxc_demo"."stock")
-- params {}
-- statement 39
SELECT EXISTS (SELECT 1 FROM "sxc_demo"."bom_line" WHERE "parent_id" IS NOT NULL AND "child_id" IS NOT NULL)
-- params {}
-- statement 40
ROLLBACK
-- params {}
-- statement 41
BEGIN TRANSACTION READ ONLY
-- params {}
-- statement 42
SET LOCAL statement_timeout = 120000
-- params {}
-- statement 43
SELECT coalesce(sum(n) FILTER (WHERE k0 IS NULL), 0) AS null_keys, count(*) FILTER (WHERE n > 1 AND NOT (k0 IS NULL)) AS duplicate_keys FROM (SELECT t."part_id" AS k0, count(*) AS n FROM "sxc_demo"."part" t GROUP BY 1) k
-- params {}
-- statement 44
ROLLBACK
-- params {}
-- statement 45
SELECT current_user
-- params {}
-- statement 46
SELECT 1 FROM pg_namespace WHERE nspname = :s
-- params {"s": "sxc_out"}
-- statement 47
SELECT has_schema_privilege(CAST(:s AS text), 'USAGE'), has_schema_privilege(CAST(:s AS text), 'CREATE')
-- params {"s": "sxc_out"}
-- statement 48
BEGIN
-- params {}
-- statement 49
SET LOCAL statement_timeout = 120000
-- params {}
-- statement 50
SELECT pg_advisory_xact_lock(hashtext(:key))
-- params {"key": "semantic-crosscheck build sxc_out"}
-- statement 51
SELECT CAST(c.relname AS text), CAST(c.relkind AS text), format('%I.%I', n.nspname, c.relname),
       coalesce(obj_description(c.oid, 'pg_class'), '')
FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = :s AND c.relname = ANY(CAST(:names AS text[])) ORDER BY c.relname
-- params {"names": ["v_shape_child_exists", "v_shape_open_le_total", "v_shape_qty_positive", "v_shape_stock_nonnegative"], "s": "sxc_out"}
-- statement 52
SAVEPOINT sxc_shape
-- params {}
-- statement 53
CREATE OR REPLACE VIEW "sxc_out"."v_shape_child_exists" AS
SELECT t."parent_id", t."child_id", t."line_no"
FROM "sxc_demo"."bom_line" t
WHERE (t."child_id" IS NOT NULL AND NOT EXISTS (SELECT 1 FROM "sxc_demo"."part" c WHERE c."part_id" = t."child_id"))
-- params {}
-- statement 54
COMMENT ON VIEW "sxc_out"."v_shape_child_exists" IS 'semantic-crosscheck shape view: shape child_exists, definition 21e0e9f87b0ffb7ec083194b5323c8f7bb74e9e2a25ceff413fd2e57024d1999'
-- params {}
-- statement 55
RELEASE SAVEPOINT sxc_shape
-- params {}
-- statement 56
SAVEPOINT sxc_shape
-- params {}
-- statement 57
SELECT count(*) FROM "sxc_out"."v_shape_child_exists"
-- params {}
-- statement 58
RELEASE SAVEPOINT sxc_shape
-- params {}
-- statement 59
SAVEPOINT sxc_shape
-- params {}
-- statement 60
SELECT EXISTS (SELECT 1 FROM "sxc_demo"."bom_line" t JOIN "sxc_demo"."part" c ON c."part_id" = t."child_id") OR NOT EXISTS (SELECT 1 FROM "sxc_demo"."part")
-- params {}
-- statement 61
RELEASE SAVEPOINT sxc_shape
-- params {}
-- statement 62
SAVEPOINT sxc_shape
-- params {}
-- statement 63
CREATE OR REPLACE VIEW "sxc_out"."v_shape_qty_positive" AS
SELECT t."parent_id", t."child_id", t."line_no"
FROM "sxc_demo"."bom_line" t
WHERE (t."qty_per" IS NOT NULL AND NOT (t."qty_per" > 0))
-- params {}
-- statement 64
COMMENT ON VIEW "sxc_out"."v_shape_qty_positive" IS 'semantic-crosscheck shape view: shape qty_positive, definition cf5b670788f1be66c3c10cc03cc6ccdb34c01505e42d3922ee1c99510fd053d4'
-- params {}
-- statement 65
RELEASE SAVEPOINT sxc_shape
-- params {}
-- statement 66
SAVEPOINT sxc_shape
-- params {}
-- statement 67
SELECT count(*) FROM "sxc_out"."v_shape_qty_positive"
-- params {}
-- statement 68
RELEASE SAVEPOINT sxc_shape
-- params {}
-- statement 69
SAVEPOINT sxc_shape
-- params {}
-- statement 70
CREATE OR REPLACE VIEW "sxc_out"."v_shape_stock_nonnegative" AS
SELECT t."part_id", t."location_id"
FROM "sxc_demo"."stock" t
WHERE (t."qty" IS NOT NULL AND NOT (t."qty" >= 0))
-- params {}
-- statement 71
COMMENT ON VIEW "sxc_out"."v_shape_stock_nonnegative" IS 'semantic-crosscheck shape view: shape stock_nonnegative, definition 70e5b66bded75522e42dce56aa442c84aabdc37b07674925aad4bf46202925bf'
-- params {}
-- statement 72
RELEASE SAVEPOINT sxc_shape
-- params {}
-- statement 73
SAVEPOINT sxc_shape
-- params {}
-- statement 74
SELECT count(*) FROM "sxc_out"."v_shape_stock_nonnegative"
-- params {}
-- statement 75
RELEASE SAVEPOINT sxc_shape
-- params {}
-- statement 76
SAVEPOINT sxc_shape
-- params {}
-- statement 77
CREATE OR REPLACE VIEW "sxc_out"."v_shape_open_le_total" AS
SELECT t."order_id"
FROM "sxc_demo"."sales_order" t
WHERE (
t.qty_open > t.qty_total
)
-- params {}
-- statement 78
COMMENT ON VIEW "sxc_out"."v_shape_open_le_total" IS 'semantic-crosscheck shape view: shape open_le_total, definition 242be9d57915060b7d39e3c1445375586ac8abba9108a8e1a571e5a3bb7c4918'
-- params {}
-- statement 79
RELEASE SAVEPOINT sxc_shape
-- params {}
-- statement 80
SAVEPOINT sxc_shape
-- params {}
-- statement 81
SELECT count(*) FROM "sxc_out"."v_shape_open_le_total"
-- params {}
-- statement 82
RELEASE SAVEPOINT sxc_shape
-- params {}
-- statement 83
COMMIT
-- params {}
-- statement 84
BEGIN
-- params {}
-- statement 85
SET LOCAL statement_timeout = 120000
-- params {}
-- statement 86
SELECT pg_advisory_xact_lock(hashtext(:key))
-- params {"key": "semantic-crosscheck build sxc_out"}
-- statement 87
SELECT CAST(c.relname AS text), CAST(c.relkind AS text), format('%I.%I', n.nspname, c.relname),
       coalesce(obj_description(c.oid, 'pg_class'), '')
FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = :s AND c.relname = ANY(CAST(:names AS text[])) ORDER BY c.relname
-- params {"names": ["has_component_closure", "has_component_cycles"], "s": "sxc_out"}
-- statement 88
DROP TABLE IF EXISTS pg_temp.sxc_edge
-- params {}
-- statement 89
CREATE TEMP TABLE pg_temp.sxc_edge AS
            SELECT "parent_id" AS parent, "child_id" AS child, sum("qty_per")::numeric AS q,
                   count(*) - count("qty_per") AS lines_without_q
            FROM "sxc_demo"."bom_line"
            WHERE "parent_id" IS NOT NULL AND "child_id" IS NOT NULL
            GROUP BY "parent_id", "child_id"
-- params {}
-- statement 90
CREATE INDEX ON pg_temp.sxc_edge (parent)
-- params {}
-- statement 91
ANALYZE pg_temp.sxc_edge
-- params {}
-- statement 92
SELECT count(*) FROM pg_temp.sxc_edge
-- params {}
-- statement 93
SELECT count(*) FROM "sxc_demo"."bom_line" WHERE "parent_id" IS NULL OR "child_id" IS NULL
-- params {}
-- statement 94
SELECT coalesce(sum(lines_without_q), 0) FROM pg_temp.sxc_edge
-- params {}
-- statement 95
SELECT count(*) FROM pg_temp.sxc_edge WHERE q IS NULL
-- params {}
-- statement 96
DROP TABLE IF EXISTS pg_temp.sxc_reach
-- params {}
-- statement 97
CREATE TEMP TABLE pg_temp.sxc_reach AS
            WITH RECURSIVE reach(a, d) AS (
              SELECT parent, child FROM pg_temp.sxc_edge
              UNION
              SELECT r.a, e.child FROM reach r JOIN pg_temp.sxc_edge e ON e.parent = r.d
            ) SELECT a, d FROM reach
-- params {}
-- statement 98
CREATE INDEX ON pg_temp.sxc_reach (a, d)
-- params {}
-- statement 99
SELECT count(*) FROM pg_temp.sxc_reach WHERE a = d
-- params {}
-- statement 100
DROP TABLE IF EXISTS pg_temp.sxc_level
-- params {}
-- statement 101
DROP TABLE IF EXISTS pg_temp.sxc_next
-- params {}
-- statement 102
DROP TABLE IF EXISTS pg_temp.sxc_acc
-- params {}
-- statement 103
DROP TABLE IF EXISTS pg_temp.sxc_closure_new
-- params {}
-- statement 104
CREATE TEMP TABLE pg_temp.sxc_level AS
            SELECT parent AS ancestor, child AS descendant, 1 AS depth, 1::numeric AS paths, q AS qty FROM pg_temp.sxc_edge
-- params {}
-- statement 105
CREATE TEMP TABLE pg_temp.sxc_acc AS TABLE pg_temp.sxc_level
-- params {}
-- statement 106
SELECT count(*) FROM pg_temp.sxc_level
-- params {}
-- statement 107
DROP TABLE IF EXISTS pg_temp.sxc_next
-- params {}
-- statement 108
CREATE TEMP TABLE pg_temp.sxc_next AS
                SELECT l.ancestor, e.child AS descendant, l.depth + 1 AS depth, sum(l.paths) AS paths, sum(l.qty * e.q) AS qty
                FROM pg_temp.sxc_level l JOIN pg_temp.sxc_edge e ON e.parent = l.descendant
                GROUP BY l.ancestor, e.child, l.depth
-- params {}
-- statement 109
INSERT INTO pg_temp.sxc_acc SELECT * FROM pg_temp.sxc_next
-- params {}
-- statement 110
DROP TABLE pg_temp.sxc_level
-- params {}
-- statement 111
ALTER TABLE pg_temp.sxc_next RENAME TO sxc_level
-- params {}
-- statement 112
SELECT count(*) FROM pg_temp.sxc_level
-- params {}
-- statement 113
DROP TABLE IF EXISTS pg_temp.sxc_next
-- params {}
-- statement 114
CREATE TEMP TABLE pg_temp.sxc_next AS
                SELECT l.ancestor, e.child AS descendant, l.depth + 1 AS depth, sum(l.paths) AS paths, sum(l.qty * e.q) AS qty
                FROM pg_temp.sxc_level l JOIN pg_temp.sxc_edge e ON e.parent = l.descendant
                GROUP BY l.ancestor, e.child, l.depth
-- params {}
-- statement 115
INSERT INTO pg_temp.sxc_acc SELECT * FROM pg_temp.sxc_next
-- params {}
-- statement 116
DROP TABLE pg_temp.sxc_level
-- params {}
-- statement 117
ALTER TABLE pg_temp.sxc_next RENAME TO sxc_level
-- params {}
-- statement 118
SELECT count(*) FROM pg_temp.sxc_level
-- params {}
-- statement 119
CREATE TEMP TABLE pg_temp.sxc_closure_new AS
            SELECT ancestor, descendant, min(depth) AS min_depth, max(depth) AS max_depth,
                   sum(paths) AS path_count, sum(qty) AS qty
            FROM pg_temp.sxc_acc GROUP BY ancestor, descendant
-- params {}
-- statement 120
ALTER TABLE pg_temp.sxc_closure_new ADD PRIMARY KEY (ancestor, descendant)
-- params {}
-- statement 121
SELECT max_depth, count(*) FROM pg_temp.sxc_closure_new GROUP BY max_depth ORDER BY max_depth
-- params {}
-- statement 122
SELECT count(*) FROM pg_temp.sxc_closure_new
-- params {}
-- statement 123
SELECT coalesce(sum(path_count), 0) FROM pg_temp.sxc_closure_new
-- params {}
-- statement 124
SELECT count(*) FROM pg_temp.sxc_closure_new WHERE path_count > 1
-- params {}
-- statement 125
SELECT coalesce(max(max_depth), 0) FROM pg_temp.sxc_closure_new
-- params {}
-- statement 126
CREATE TABLE sxc_out.has_component_closure (LIKE pg_temp.sxc_closure_new INCLUDING DEFAULTS)
-- params {}
-- statement 127
ALTER TABLE sxc_out.has_component_closure ADD PRIMARY KEY (ancestor, descendant)
-- params {}
-- statement 128
CREATE INDEX ON sxc_out.has_component_closure (descendant)
-- params {}
-- statement 129
COMMENT ON TABLE "sxc_out"."has_component_closure" IS 'semantic-crosscheck closure table: hierarchy has_component, definition 391bd4b3bf84ea1be1b486b791b39be9d36a08346b2be542f762baaadc144f74'
-- params {}
-- statement 130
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
            ) SELECT action, count(*) FROM m GROUP BY action
-- params {}
-- statement 131
SELECT (SELECT count(*) FROM (SELECT ancestor, descendant, min_depth, max_depth, path_count, qty FROM sxc_out.has_component_closure EXCEPT ALL SELECT ancestor, descendant, min_depth, max_depth, path_count, qty FROM pg_temp.sxc_closure_new) a)
                                   + (SELECT count(*) FROM (SELECT ancestor, descendant, min_depth, max_depth, path_count, qty FROM pg_temp.sxc_closure_new EXCEPT ALL SELECT ancestor, descendant, min_depth, max_depth, path_count, qty FROM sxc_out.has_component_closure) b)
-- params {}
-- statement 132
ANALYZE sxc_out.has_component_closure
-- params {}
-- statement 133
COMMIT
-- params {}
-- statement 134
SELECT DISTINCT CAST(c.relname AS text), CAST(c.relkind AS text), format('%I.%I', n.nspname, c.relname),
       coalesce(obj_description(c.oid, 'pg_class'), ''), CAST(s.oid AS bigint)
FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
JOIN pg_catalog.pg_rewrite r ON r.ev_class = c.oid
JOIN pg_catalog.pg_depend d ON d.classid = 'pg_catalog.pg_rewrite'::regclass AND d.objid = r.oid
  AND d.refclassid = 'pg_catalog.pg_class'::regclass
JOIN pg_catalog.pg_class s ON s.oid = d.refobjid AND s.relnamespace <> c.relnamespace
JOIN pg_catalog.pg_namespace sn ON sn.oid = s.relnamespace AND sn.nspname NOT IN ('pg_catalog', 'information_schema')
WHERE n.nspname = :s AND c.relkind = 'v'
-- params {"s": "sxc_out"}
-- statement 135
BEGIN TRANSACTION READ ONLY
-- params {}
-- statement 136
SET LOCAL statement_timeout = 120000
-- params {}
-- statement 137
WITH RECURSIVE ends(name, type, coll) AS (
        SELECT a.attname, a.atttypid, a.attcollation FROM pg_catalog.pg_attribute a
        WHERE a.attrelid = to_regclass(:table) AND a.attnum > 0 AND NOT a.attisdropped AND a.attname IN (:parent, :child)
        UNION ALL
        SELECT e.name, t.typbasetype, e.coll FROM ends e JOIN pg_catalog.pg_type t ON t.oid = e.type WHERE t.typtype = 'd'
    )
    SELECT e.name, CASE WHEN n.nspname = 'pg_catalog' THEN t.typname ELSE '' END, coalesce(c.collisdeterministic, true)
    FROM ends e JOIN pg_catalog.pg_type t ON t.oid = e.type AND t.typtype <> 'd'
    JOIN pg_catalog.pg_namespace n ON n.oid = t.typnamespace
    LEFT JOIN pg_catalog.pg_collation c ON c.oid = e.coll
-- params {"child": "child_id", "parent": "parent_id", "table": "sxc_demo.bom_line"}
-- statement 138
SELECT (SELECT count(*) FROM "sxc_demo"."bom_line"),
        (SELECT count(*) FROM (SELECT "parent_id" FROM "sxc_demo"."bom_line" WHERE "parent_id" IS NOT NULL AND "child_id" IS NOT NULL UNION SELECT "child_id" FROM "sxc_demo"."bom_line" WHERE "parent_id" IS NOT NULL AND "child_id" IS NOT NULL) n)
-- params {}
-- statement 139
WITH below AS (
                SELECT ancestor, count(*) AS n FROM "sxc_out"."has_component_closure" GROUP BY ancestor)
            SELECT count(*), count(*) FILTER (WHERE x.min_depth = 1),
                   coalesce(sum(1 + coalesce(b.n, 0)) FILTER (WHERE x.min_depth = 1), 0),
                   (SELECT count(*) FROM (SELECT DISTINCT "parent_id", "child_id" FROM "sxc_demo"."bom_line" WHERE "parent_id" IS NOT NULL AND "child_id" IS NOT NULL) e)
            FROM "sxc_out"."has_component_closure" x LEFT JOIN below b ON b.ancestor = x.descendant
-- params {}
-- statement 140
WITH RECURSIVE ends(name, declared, type, modifier) AS (
        SELECT a.attname, pg_catalog.format_type(a.atttypid, a.atttypmod), a.atttypid, a.atttypmod
        FROM pg_catalog.pg_attribute a
        WHERE a.attrelid = to_regclass(:table) AND a.attnum > 0 AND NOT a.attisdropped AND a.attname IN (:parent, :child)
        UNION ALL
        SELECT e.name, e.declared, t.typbasetype, t.typtypmod
        FROM ends e JOIN pg_catalog.pg_type t ON t.oid = e.type WHERE t.typtype = 'd'
    )
    SELECT e.name, e.declared, pg_catalog.format_type(e.type, e.modifier)
    FROM ends e JOIN pg_catalog.pg_type t ON t.oid = e.type AND t.typtype <> 'd'
-- params {"child": "qty_per", "parent": "qty_per", "table": "sxc_demo.bom_line"}
-- statement 141
ROLLBACK
-- params {}
