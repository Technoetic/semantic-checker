"""Every refusal of config.py, one wrong configuration each: the message starts with the place and says what is wrong.

Why: about half of the refusals were reached by no test, so one of them could disappear unnoticed; and a misspelled or
missing key in most tables ended in "Measure.__init__() got an unexpected keyword argument 'where'", which names neither the
allowed keys nor, for [cube] and [verify], the table.

CASES holds (place, change, part of the message). A change maps a dotted path of BASE to a new value (GONE removes the key,
an index one past the end appends). The test also watches which call of config._err was reached: every case has one of its
own, so two cases that end in the same refusal, or a case that stops earlier than meant, fail.
"""

import ast
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pgfixture  # noqa: F401 - puts the scripts folder on sys.path
from semantic_crosscheck import config
from semantic_crosscheck.result import EXIT_CONFIG, StageError

GONE = object()
SECRET = "postgresql://app:SECRET@host/db"
SECOND = {"edge": "line", "node": "part", "parent": "parent_id", "child": "child_id", "quantity": "qty"}
DATED = {"entity": "stock", "column": "qty", "agg": "sum", "by": "part_id", "date_column": "counted_on"}
NET = {"agg": "combine", "terms": {"on_hand": 1, "received": -1}}
RECEIVED = {"entity": "line", "column": "qty", "agg": "sum", "by": "child_id"}
SHARE = {"agg": "ratio", "numerator": "on_hand", "denominator": "received"}
LINEAGE = {"ddl": "views.sql", "base_tables": ["app.part"]}
PINNED = {"spec": "challenge.toml", "sha256": "ab"}
ROW = {"part_id": "P1", "on_hand": 1}
BASE = {
    "version": 1,
    "source": {"schemas": ["app"]},
    "entities": {"part": {"table": "app.part", "key": ["part_id"]},
                 "line": {"table": "app.line", "key": ["parent_id", "child_id"]},
                 "stock": {"table": "app.stock", "key": ["part_id", "place"]}},
    "hierarchies": {"has": dict(SECOND)},
    "shapes": [{"id": "known_child", "target": "line", "path": "child_id", "class": "part"},
               {"id": "positive", "target": "line", "path": "qty", "min_exclusive": 0}],
    "measures": {"on_hand": {"entity": "stock", "column": "qty", "agg": "sum", "by": "part_id"}},
    "ontology": {"hierarchy": "has", "class_column": "kind", "classes": {"raw": "Raw", "made": "Made"},
                 "no_children": ["raw"], "defined": [{"name": "Assembly", "kind": "has_child"}]},
    "cube": {},
    "verify": {},
    "gold": [{"id": "stock", "sql": "stock.sql", "key": "part_id",
              "cube_query": {"dimensions": ["part.part_id"], "measures": ["m_on_hand.value"]},
              "map": {"part_id": "part.part_id", "on_hand": "m_on_hand.value"}}],
}


def case(**changes) -> dict:
    """A [[gold.expect]] entry of the gold query of BASE."""
    return {"gold.0.expect": [{k: v for k, v in {"source": "captured", "rows": [ROW], **changes}.items() if v is not GONE}]}


NO_NAME = "invalid identifier: '{}' (use ^[a-z_][a-z0-9_]*$)"
COLUMN_VIEW = ("Columns are named in lower case with letters, digits and underscores: make a view that gives the column such a name (or "
               "holds the calculated value) and name the view as the table of the entity")
TABLE_VIEW = ("Schemas and tables are named in lower case with letters, digits and underscores: make a view with such a name, in a "
              "schema with such a name, and name the view as the table of the entity")
CLAIM = {"id": "c1", "claim": "a text",
         "evidence": [{"id": "e1", "doi": "10.1000/x", "source": "paper", "quote": {"exact": "a text", "location": "p. 1"}}]}
COMPLETE = {     # what BASE leaves out: the optional tables and keys
    **case(source="authored", spec="count them", partial=True, params={"p": 1}),
    "gold.0.params": {"p": {"strata": ["top"], "hierarchy": "has"}}, "gold.0.zero_if_null": ["on_hand"], "gold.0.decision": "calc.one",
    "source": {"dsn_env": "SXC_PG_DSN", "schemas": ["app"], "output_schema": "out", "statement_timeout_ms": 5000,
               "data_fingerprint": "disclose", "runtime_evidence": False},
    "entities.part.allow_empty": False, "hierarchies.has.max_depth": 5, "hierarchies.has.on_cycle": "error",
    "shapes.0.severity": "warning", "shapes.0.fk_ddl": "review_only", "shapes.1.max_inclusive": 9.5,
    "measures.on_hand.filter": {"place": ["MAIN"]}, "measures.on_hand.filter_normalized": {"part_id": ["P1"]},
    "measures.on_hand.closure_join": "descendant", "ontology.iri": "https://example.org/parts#",
    "ontology.defined.1": {"name": "Pair", "kind": "contains_class", "class": "raw"},
    "cube": {"version": config.CUBE_VERSION, "port": 4000, "dsn_env": "SXC_PG_DSN"},
    "verify": {"sweep_k": 5, "seed": 1, "mutation_operators": ["default"], "accepted_gaps": ["measures.on_hand"]},
    "census": {"exclude": ["build"]}, "challenge": {**PINNED, "sha256": "a" * 64}, "pairs": {"bind": True},
    "data_rules": {"file": "rules.toml", "views": True}, "semantic_preflight": {"contract": "c.json", "plan": "p.json"},
    "claims": {"sources": [{"id": "paper", "file": "paper.txt", "sha256": "a" * 64}],
               "editions": [{"claim": "c1", "edition": 1, "source": "paper"}]},
    "prior_insights": [CLAIM], "findings": [{**CLAIM, "id": "f1", "status": "active"}],
    "decisions": {"calc": {"options": {"one": {"overrides": {"hierarchies.has.max_depth": 6}}, "two": {"excluded": "no"}}}},
    "universes": {"u": {"decisions": {"calc": "one"}}, "w": {"derived_from": "u", "decisions": {"calc": "one"}}},
}


CASES = (
    # numbers, names and files
    ("verify.sweep_k", {"verify.sweep_k": "many"}, "must be an integer >= 1 (got str)"),
    ("cube.port", {"cube.port": 70000}, "must be an integer 0..65535"),
    ("source.dsn_env", {"source.dsn_env": SECRET}, "must be the NAME of an environment variable"),
    ("source.password", {"source.password": "SECRET"}, "credentials are never stored in the config"),
    ("output", {"output": {}}, "the [output] table was removed"),
    ("measure", {"measure": {}}, "unknown top-level key (expected version, source, entities"),
    ("cube", {"cube": 3}, "must be a table"),
    ("measures", {"measures": [{}]}, "write each entry as a table with its name, [measures.<name>]"),
    ("gold", {"gold": {"id": "stock"}}, "write each entry as [[gold]]"),
    ("shapes[1] positive", {"shapes.1.min_exclusive": True}, "bound must be a number, got True"),
    ("shapes[1] positive", {"shapes.1.min_exclusive": "none"}, "bound must be a number, got 'none'"),
    ("semantic_preflight.contract", {"semantic_preflight": {"contract": "../c.json", "plan": "p.json"}},
     "must be a nonempty relative file path without traversal"),
    # optional tables
    ("census.exclude", {"census": {"exclude": "build"}}, "use a list of at most 256 non-empty pattern strings"),
    ("claims", {"claims": []}, "must be a table with sources = []"),
    ("challenge.sha256", {"challenge": PINNED}, "must be 64 lowercase hexadecimal digits"),
    ("pairs.bind", {"pairs": {"bind": "yes"}}, "must be a boolean (true or false)"),
    ("data_rules.file", {"data_rules": {}}, "is required: the rule file, relative to this configuration"),
    ("data_rules.views", {"data_rules": {"file": "rules.toml", "views": 1}}, "must be a boolean (true or false)"),
    # [source] and [entities]
    ("version", {"version": 2}, "only version = 1 is supported"),
    ("source.data_revision_sql_file", {"source.data_revision_sql_file": 5}, "must be a SQL file name or an empty string"),
    ("source.runtime_evidence", {"source.runtime_evidence": "yes"}, "must be a boolean (true or false)"),
    ("source.schemas", {"source.schemas": []}, "list the source schemas"),
    ("source.output_schema", {"source.output_schema": "app"}, "the output schema must differ from the source schemas"),
    ("entities.part", {"entities.part.key": []}, "key is required"),
    ("entities.part", {"entities.part.table": "app.Part"}, "invalid identifier: 'Part' (use ^[a-z_][a-z0-9_]*$)"),
    ("entities.part", {"entities.part.table": "other.part"}, "table schema 'other' is not listed in source.schemas"),
    ("hierarchies.has", {"hierarchies.has.edge": "lines"}, "unknown entity 'lines'"),
    # lookup of [entities.<name>], and the measures that read one
    ("entities.stock.lookup", {"entities.stock.lookup": "part_id"}, 'must be a table, such as lookup = { customer = "customer_id" }'),
    ("entities.stock.lookup.maker", {"entities.stock.lookup": {"maker": "part_id"}},
     'no entity is called maker: write maker = { entity = "<the entity>", by = "<the column>" }'),
    ("entities.stock.lookup.part", {"entities.stock.lookup": {"part": 5}}, "must be the column that holds the key"),
    ("entities.stock.lookup.part", {"entities.stock.lookup": {"part": {"entity": "maker", "by": "part_id"}}},
     "entity must be the name of an entry of [entities]"),
    ("entities.stock.lookup.part", {"entities.stock.lookup": {"part": {"entity": "part", "only_row": False}}}, "only_row can only be true"),
    ("entities.stock.lookup.part", {"entities.stock.lookup": {"part": {"entity": "part", "by": "part_id", "only_row": True}}},
     "needs either by, the column that holds the key of entities.part, or only_row = true"),
    ("entities.stock.lookup.part", {"entities.stock.lookup": {"part": {"entity": "part", "by": 5}}}, "by must be a string or a list of strings"),
    ("entities.stock.lookup.line", {"entities.stock.lookup": {"line": "part_id"}},
     "by names 1 column(s), and the key of entities.line has 2 (parent_id, child_id): name one for each of them, in this order"),
    ("entities.stock.lookup.up", {"entities.stock.lookup": {"up": {"entity": "part", "by": "top.kind"}, "top": {"entity": "part", "by": "up.kind"}}},
     "up -> top -> up is a circle"),
    ("measures.on_hand", {"measures.on_hand.column": "part.weight"},
     'entities.stock has no lookup part. Add it to entities.stock, such as lookup = { part = "<the column that holds its key>" }'),
    ("measures.on_hand", {"entities.stock.lookup": {"part": "part_id"}, "measures.on_hand.by": "part.maker.city"},
     'a name has one lookup and one column. Add a lookup maker to entities.stock that goes on from part (by = "part.<column>")'),
    ("measures.on_hand", {"entities.stock.lookup": {"part": "part_id"}, "measures.on_hand.filter": {"part": {"kind": ["raw"]}}},
     'filter: a name with a dot needs quotes in TOML. Write filter = { "part.kind" = [...] }'),
    ("entities.stock.lookup." + "p" * 40, {"entities.stock.lookup": {"p" * 40: {"entity": "part", "by": "part_id"}},
                                           "measures.on_hand.column": "p" * 40 + "." + "c" * 22},
     "which has 64 characters, and PostgreSQL ends a name after 63: give the lookup a shorter name"),
    ("entities.stock.lookup.part", {"entities.stock.lookup": {"part": "part_id"}, "measures.on_hand.column": "part.kind",
                                    "measures.on_hand.by": "part__kind"},
     "measures.on_hand reads part.kind as part__kind, and that is the name of part__kind too: give the lookup another name"),
    # [cube] and [verify]
    ("cube.version", {"cube.version": "1.0.0"}, "this release pins Cube"),
    ("verify.mutant_observation", {"verify.mutant_observation": "some"}, 'use "first" or "all"'),
    ("verify.shacl_pairs", {"verify.shacl_pairs": "yes"}, "must be a boolean (true or false)"),
    ("verify.existence_witness", {"verify.existence_witness": 1}, "must be a boolean (true or false)"),
    ("verify.gold_observation", {"verify.gold_observation": "strict"}, 'use "disclose" or "require"'),
    ("verify.doctor_observation", {"verify.doctor_observation": "strict"}, 'use "disclose" or "require"'),
    ("verify.gold_lineage.check_deployed", {"verify.gold_lineage": {**LINEAGE, "check_deployed": "yes"}},
     "must be true or false"),
    ("verify.gold_lineage.ddl", {"verify.gold_lineage": {**LINEAGE, "ddl": "views.txt"}}, "must name a local SQL file"),
    ("verify.gold_lineage.base_tables", {"verify.gold_lineage": {**LINEAGE, "base_tables": "app.part"}},
     "use a list of at most 256 qualified table names"),
    ("verify.gold_lineage.base_tables", {"verify.gold_lineage": {**LINEAGE, "base_tables": ["part"]}},
     "use distinct schema-qualified base table names"),
    ("verify.mutation_operators", {"verify.mutation_operators": 5}, "list of operator names"),
    ("verify.accepted_gaps", {"verify.accepted_gaps": "measures.on_hand"}, "must be a list of strings"),
    ("verify.accepted_gaps[1]", {"verify.accepted_gaps": ["measures.on_hand", "measures.gone"]},
     "names no measure, hierarchy, ontology.class_column, facet or V4 check"),
    # [hierarchies] and [[shapes]]
    ("hierarchies." + "h" * 53, {"hierarchies." + "h" * 53: SECOND}, "the name has 53 characters, at most 52 are allowed"),
    ("hierarchies.has", {"hierarchies.has.child": "parent_id"}, "parent and child are the same column 'parent_id'"),
    ("hierarchies.has", {"hierarchies.has.node": "line"}, "the node entity needs a single-column key"),
    ("hierarchies.has", {"hierarchies.has.on_cycle": "skip"}, "on_cycle must be error or report"),
    ("hierarchies.has.quantity", {"hierarchies.has.quantity": "1"}, "leave the key out when every line counts as 1"),
    ("shapes[1] known_child", {"shapes.1.id": "known_child"}, "duplicate shape id"),
    ("shapes[1] positive", {"shapes.1.path": GONE}, "min_exclusive needs path"),
    ("shapes[0] known_child", {"shapes.0.path": GONE}, "class needs path"),
    ("shapes[0] known_child", {"shapes.0.class": "line"}, "class entity needs a single-column key"),
    ("shapes[1] positive", {"shapes.1.min_exclusive": GONE}, "a shape needs class, a bound, or sql_violation"),
    ("shapes[1] positive", {"shapes.1.severity": "info"}, "bad severity or fk_ddl"),
    ("shapes[1] positive", {"shapes.1.fk_ddl": "review_only"}, "fk_ddl needs class"),
    # [measures]
    ("measures.on_hand", {"measures.on_hand.filter": {"place": []}}, "'place'"),
    ("measures.on_hand", {"measures.on_hand.filter": {"place": [1.5]}}, "'place'"),
    ("measures.on_hand", {"measures.on_hand.filter_normalized": {"place": ["main"]}}, "must be upper-case and trimmed"),
    ("measures.on_hand", {"measures.on_hand.filter": {"place": ["MAIN"]},
                          "measures.on_hand.filter_normalized": {"place": ["MAIN"]}},
     "a column cannot be in both filter and filter_normalized"),
    ("measures.on_hand", {"measures.on_hand.agg": "median"},
     "agg must be one of sum, count, min, max, avg, count_distinct, combine, ratio"),
    ("measures.on_hand", {"measures.on_hand.closure_join": "middle"}, "closure_join must be '', ancestor or descendant"),
    ("measures.on_hand", {"measures.on_hand": {**DATED, "closure_join": "ancestor"}},
     "a dated (row-level) measure cannot be joined to the closure"),
    ("measures.on_hand", {"measures.on_hand.closure_join": "ancestor", "hierarchies.second": SECOND},
     "closure_join needs exactly one hierarchy"),
    ("measures.on_hand", {"measures.on_hand.filter_not": ["MAIN"]}, "filter_not must be a table of columns"),
    ("measures.on_hand", {"measures.on_hand.filter": {"place": [True, "MAIN"]}}, "true and false stand alone"),
    ("measures.on_hand", {"measures.on_hand.filter_not": {"place": ["a\\b"]}}, "value 1 holds a backslash"),
    ("measures.on_hand", {"measures.on_hand.filter": {"place": ["MAIN"]}, "measures.on_hand.filter_not": {"place": ["SUB"]}},
     "a column in filter_not cannot be in filter or filter_normalized as well"),
    ("measures.on_hand", {"measures.on_hand.filter_range": 5}, "filter_range must be a table of columns"),
    ("measures.on_hand.filter_range.qty", {"measures.on_hand.filter_range": {"qty": {}}}, "at least one bound"),
    ("measures.on_hand.filter_range.qty.min_inclusive", {"measures.on_hand.filter_range": {"qty": {"min_inclusive": "much"}}},
     'a bound is a number, a number as text such as "0.50" or a day'),
    ("measures.on_hand.filter_range.qty", {"measures.on_hand.filter_range": {"qty": {"min_inclusive": 1,
                                                                                     "max_inclusive": "2026-01-31"}}},
     "one bound is a number and the other one a day"),
    ("measures.on_hand.filter_range.qty", {"measures.on_hand.filter_range": {"qty": {"min_exclusive": 1, "max_inclusive": 1}}},
     "no value lies between these bounds"),
    ("measures.on_hand.filter_range.qty", {"measures.on_hand.filter_range": {"qty": {"max_inclusive": "9999-12-31"}}},
     "no day comes after 9999-12-31: leave this bound out"),
    ("measures.on_hand", {"measures.on_hand.timezone": "Asia/Seoul"}, "timezone says whose days date_column has"),
    ("measures.on_hand.timezone", {"measures.on_hand": {**DATED, "timezone": "Seoul"}}, "such as Asia/Seoul"),
    ("measures.on_hand", {"measures.on_hand.agg": "avg", "measures.on_hand.closure_join": "ancestor"},
     "an agg of avg does not add up"),
    ("measures.on_hand", {"measures.on_hand.scale": 100}, 'scale is only for agg = "ratio"'),
    ("measures.on_hand", {"measures.on_hand.factor": 60}, 'factor must name a column with numbers, such as "unit.minutes". For a fixed number '
                                                          'add a measure with agg = "combine" and one term, such as terms = { on_hand = 60 }'),
    ("measures.on_hand", {"measures.on_hand.agg": "count", "measures.on_hand.divisor": "pack"},
     'divisor is only for agg = "sum" or "avg", and this measure has agg = "count": remove divisor, or choose one of the two'),
    # measures made of other measures
    ("measures.net", {"measures.received": RECEIVED, "measures.net": {**NET, "by": "part_id"}},
     "a combine measure takes by from the measures that it names"),
    ("measures.net", {"measures.net": {"agg": "combine", "terms": {"on_hand": 1}}}, "terms needs at least two measures"),
    ("measures.net.terms.received", {"measures.received": RECEIVED, "measures.net": {**NET, "terms": {"on_hand": 1, "received": 0}}},
     "must be a number other than 0"),
    ("measures.net", {"measures.net": NET}, "terms.received must name an entry of [measures]"),
    ("measures.share", {"measures.received": {**RECEIVED, "agg": "max"}, "measures.share": SHARE},
     'denominator names received with agg = "max", and a ratio measure can be made only of sum, count, combine measures'),
    ("measures.share", {"measures.share": {**SHARE, "denominator": "on_hand"}}, "are the same measure"),
    ("measures.net", {"measures.received": {**RECEIVED, "date_column": "due"}, "measures.net": NET},
     "its measures (on_hand, received) must agree in date_column: give all of them a date_column or none"),
    ("measures.net", {"measures.received": RECEIVED, "measures.net": NET, "hierarchies.second": SECOND},
     "count by columns of different names: set node in all of them"),
    # [ontology]
    ("ontology.hierarchy", {"ontology.hierarchy": "other"}, "unknown hierarchy 'other'"),
    ("ontology.iri", {"ontology.iri": "parts"}, "iri must be an http(s) IRI ending with # or /"),
    ("ontology.classes", {"ontology.classes.raw": "1st class"}, "bad OWL class name '1st class'"),
    ("ontology.classes", {"ontology.classes.raw": "Made"}, "OWL class names must be distinct"),
    ("ontology.no_children", {"ontology.no_children": ["bought"]}, "'bought' is not a key of ontology.classes"),
    ("ontology.no_children", {"ontology.no_children": ["raw", "raw"]}, "list each class value at most once"),
    ("ontology.defined[0]", {"ontology.defined.0.name": "Raw"}, "bad or duplicate defined class name 'Raw'"),
    ("ontology.defined[0]", {"ontology.defined.0.kind": "has_two"}, "kind must be one of ('has_child', "),
    ("ontology.defined[0]", {"ontology.defined.0.kind": "contains_class"}, "class '' must be a key of ontology.classes"),
    # [[gold]]
    ("gold[1] stock", {"gold.1": BASE["gold"][0]}, "duplicate gold id"),
    ("gold[0] stock", {"gold.0.sql": "gone.sql"}, "gold SQL file not found: gone.sql"),
    ("gold[0] stock", {"gold.0.key": []}, "key and map are required"),
    ("gold[0] stock", {"gold.0.zero_if_null": ["on_order"]}, "column 'on_order' is not in map"),
    ("gold[0] stock", {"gold.0.map.on_hand": "on_hand"}, "bad Cube member 'on_hand' (use cube.member)"),
    ("gold[0] stock", {"gold.0.cube_query.measures": []}, "map must cover exactly the cube_query dimensions and measures"),
    ("gold[0] stock", {"gold.0.cube_query.timeDimensions": [{"dimension": "m_on_hand.ts", "granularity": "hour"}]},
     "granularity must be one of day, week, month, quarter, year"),
    ("gold[0] stock", {"measures.on_hand": {**DATED, "timezone": "Asia/Seoul"}, "gold.0.cube_query.timezone": "Asia/Seoul"},
     "cube_query.timezone and the timezone of measures.on_hand would both move the days"),
    ("gold[0] stock", {"gold.0.decimals": 2}, "decimals must be a table of gold columns"),
    ("gold[0] stock", {"gold.0.decimals": {"part_id": 2}}, "decimals 'part_id': name a column of map that is not in key"),
    ("gold[0] stock", {"measures.on_hand.agg": "avg"},
     "on_hand shows measures.on_hand, the result of a division, whose last digits depend on how it is written. Say how many "
     "decimals the gold SQL rounds to, for example decimals = { on_hand = 2 }"),
    ("gold[0] stock params.p", {"gold.0.params": {"p": {}}}, "give exactly one of strata, values_of, values"),
    ("gold[0] stock params.p", {"gold.0.params": {"p": {"strata": ["bottom"]}}}, "unknown stratum 'bottom' (one of "),
    ("gold[0] stock params.p", {"gold.0.params": {"p": {"strata": ["top"], "hierarchy": "other"}}},
     "unknown hierarchy 'other'"),
    ("gold[0] stock params.p", {"gold.0.params": {"p": {"strata": ["top"]}}, "hierarchies.second": SECOND},
     "name the hierarchy (the config has zero or several)"),
    ("gold[0] stock", {"gold.0.params": {"p": {"values": [1]}, "q": {"values": [1]}}}, "sweep one parameter per gold query"),
    ("gold[0] stock", {"gold.0.params": {"p": {"values": [1]}}, "gold.0.param_sets": [{"p": 1}]},
     "use either params or param_sets"),
    ("gold[0] stock", {"gold.0.param_sets": [{}]}, "param_sets entries must be non-empty tables"),
    ("gold[8] g8", {"gold": [{**BASE["gold"][0], "id": f"g{i}", "param_sets": [{"p": 1, "q": 1}],
                              "pair_domain": {"values": {"p": [1], "q": [1]}}} for i in range(9)]},
     "at most eight gold queries may declare a pair_domain"),
    # [[gold.expect]]: the messages name keys and positions, never an expected value
    ("gold[0] stock", {"gold.0.expect": {"source": "captured"}}, "expect must be an array of tables ([[gold.expect]])"),
    ("gold[0] stock expect[0]", case(source="guess"), "source is required"),
    ("gold[0] stock expect[0]", case(spec=5), "spec must be a string"),
    ("gold[0] stock expect[0]", case(source="authored"), "an authored case needs spec"),
    ("gold[0] stock expect[0]", case(partial="yes"), "partial must be a boolean (true or false)"),
    ("gold[0] stock expect[0]", case(params=[]), "params must be a table of the gold query's parameter values"),
    ("gold[0] stock expect[0]", case(params={"p": 1}), "the gold query has no parameters: remove params"),
    ("gold[0] stock expect[0]", {**case(params={"q": 1}), "gold.0.params": {"p": {"values": [1]}}},
     "params must bind exactly the gold query's parameters (p)"),
    ("gold[0] stock expect[0]", {**case(params={"p": [1]}), "gold.0.params": {"p": {"values": [1]}}},
     "params values must be strings, numbers, booleans, dates or times"),
    ("gold[0] stock expect[0]", case(rows=GONE), "rows is required (rows = [] expects no rows)"),
    ("gold[0] stock expect[0]", case(fixture_sha256="ab"), "fixture_sha256 must be the 64 lowercase hexadecimal digits"),
    ("gold[0] stock expect[0]", case(spec_source={"path": "spec.md"}), "spec_source is supported only for authored cases"),
    ("gold[0] stock expect[0]", case(rows={}), "rows must be an array of tables keyed by gold columns"),
    ("gold[0] stock expect[0] rows[0]", case(rows=[1]), "must be a table keyed by gold columns"),
    ("gold[0] stock expect[0] rows[0]", case(rows=[{**ROW, "place": "SECRET"}]), "names a column that is not a gold column"),
    ("gold[0] stock expect[0] rows[1]", case(partial=True, rows=[ROW, {"part_id": "P2"}]),
     "a partial case names the same columns in every row"),
    ("gold[0] stock expect[0] rows[0]", case(rows=[{"part_id": "P1"}]), "column 'on_hand' is missing"),
    ("gold[0] stock expect[0] rows[0]", case(rows=[{**ROW, "on_hand": {"null": False}}]),
     "column 'on_hand': the only table value is { null = true } (SQL NULL)"),
    ("gold[0] stock expect[0] rows[0]", {**case(rows=[{**ROW, "on_hand": {"null": True}}]),
                                         "gold.0.zero_if_null": ["on_hand"]}, "column 'on_hand' is in zero_if_null"),
    ("gold[0] stock expect[0] rows[0]", case(rows=[{**ROW, "on_hand": [1]}]),
     "column 'on_hand': values must be strings, numbers, booleans, dates or times"),
    ("gold[0] stock expect[0]", case(partial=True, rows=[{"on_hand": 1}]), "a partial case must name every key column"),
    ("gold[0] stock expect[0]", case(rows=[ROW, ROW]), "rows[0] and rows[1] have the same key"),
)
# helper functions of config.py whose every refusal must have a case above
WHOLE = ("_int", "_env_name", "_credentials", "_top_level", "_id", "_name", "_known_keys", "_named_tables", "_table_array", "_decimal",
         "_relative_file", "_census", "_claims_sources", "_challenge", "_pairs", "_data_rules", "entity", "hierarchy", "_member",
         "_expect_cases", "_expect_rows", "_accepted_gaps", "_filter_values", "_bound", "_filter_range", "_factor", "_zone",
         "_lookups", "_lookup", "_column", "_unquoted", "_shown_names",
         "_measure", "check_measures", "_parts", "_gold_periods", "_gold_decimals")


def toml(value) -> str:
    """A TOML value: JSON strings, numbers, booleans and arrays are valid TOML; tables are written inline."""
    if isinstance(value, dict):
        return "{" + ", ".join(f"{json.dumps(k)} = {toml(v)}" for k, v in value.items()) + "}"
    return "[" + ", ".join(map(toml, value)) + "]" if isinstance(value, list) else json.dumps(value)


def changed(changes: dict) -> dict:
    raw = copy.deepcopy(BASE)
    for path, value in changes.items():
        *parents, last = [int(p) if p.isdigit() else p for p in path.split(".")]
        table = raw
        for p in parents:
            table = table.setdefault(p, {}) if isinstance(table, dict) else table[p]
        if value is GONE:
            del table[last]
        elif isinstance(table, list) and last == len(table):
            table.append(copy.deepcopy(value))
        else:
            table[last] = copy.deepcopy(value)
    return raw


def refusals() -> dict[int, str]:
    """Line of every _err call in config.py -> the function that holds it."""
    found = {}

    def walk(node, function):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.Call) and isinstance(child.func, ast.Name) and child.func.id == "_err":
                found[child.lineno] = function
            walk(child, child.name if isinstance(child, ast.FunctionDef) else function)
    walk(ast.parse(Path(config.__file__).read_text(encoding="utf-8")), "")
    return found


class RefusalTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="sxc_t_refusals_")
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "crosscheck.toml"
        (self.path.parent / "stock.sql").write_text("SELECT 1", encoding="utf-8")

    def load(self, changes: dict) -> config.Config:
        text = "".join(f"{key} = {toml(value)}\n" for key, value in changed(changes).items())
        return config.loads(text.encode("utf-8"), self.path)

    def refused(self, changes: dict) -> str:
        with self.assertRaises(StageError) as caught:
            self.load(changes)
        self.assertEqual(caught.exception.exit_code, EXIT_CONFIG)
        text = str(caught.exception)
        self.assertNotIn("__init__", text)
        self.assertNotIn("SECRET", text)
        return text

    def test_the_base_is_valid(self):
        self.assertEqual(list(self.load({}).measures), ["on_hand"])
        self.assertEqual(len(self.load(case()).gold[0].expect), 1)

    def test_each_refusal_names_its_place(self):
        reached, err = {}, config._err

        def watched(ref, msg):
            reached.setdefault(sys._getframe(1).f_lineno, []).append(now)
            err(ref, msg)
        with mock.patch.object(config, "_err", watched):
            for now in CASES:
                place, changes, part = now
                with self.subTest(place=place, part=part):
                    text = self.refused(changes)
                    self.assertTrue(text.startswith(f"crosscheck.toml [{place}]: "), text)
                    self.assertIn(part, text)
        twice = [[(place, part) for place, _changes, part in cases] for cases in reached.values() if len(cases) > 1]
        self.assertEqual(twice, [], "these cases end in the same refusal")
        # test_a_misspelled_key and test_a_missing_key reach the two other refusals of _known_keys
        left = [line for line, function in refusals().items() if function in WHOLE and line not in reached]
        self.assertEqual(len(left), 2, f"refusals of config.py without a case here: lines {left}")

    def test_an_unknown_agg_comes_before_the_keys_that_it_lacks(self):
        """agg decides which keys an entry needs, so with agg = "median" alone the list of missing keys said nothing."""
        known = "agg must be one of sum, count, min, max, avg, count_distinct, combine, ratio"
        for entry, text in (({"agg": "median"}, known), ({"agg": "", "column": "qty"}, known),
                            ({"agg": "median", "colour": 1}, "unknown configuration key colour (allowed: entity, column, agg, by, "),
                            ({"column": "qty"}, "missing required key(s): entity, agg, by"),
                            ({"agg": "sum"}, "missing required key(s): entity, column, by"),
                            ({"agg": "ratio"}, "missing required key(s): numerator, denominator")):
            with self.subTest(entry=entry):
                said = self.refused({"measures.on_hand": entry})
                self.assertTrue(said.startswith(f"crosscheck.toml [measures.on_hand]: {text}"), said)

    def test_a_name_is_refused_with_its_entry(self):
        """Every name that goes into SQL: the message used to give the name alone. A schema, table or column that has another
        name in the database gets the way out over a view. A view does not help with the name of an entry, of a parameter or
        of a column that the gold SQL returns, nor with the schema that build makes."""
        bad = "Part No"
        for place, changes in (
                ("source.schemas", {"source.schemas": ["app", bad]}), ("entities.part", {"entities.part.table": f"app.{bad}"}),
                ("entities.part", {"entities.part.table": f"{bad}.part"})):
            with self.subTest(place=place, changes=str(changes)):
                self.assertEqual(self.refused(changes), f"crosscheck.toml [{place}]: {NO_NAME.format(bad)}. {TABLE_VIEW}")
        for place, changes in (
                ("entities.part", {"entities.part.key": [bad]}), ("hierarchies.has", {"hierarchies.has.parent": bad}),
                ("hierarchies.has", {"hierarchies.has.child": bad}), ("shapes[1] positive", {"shapes.1.path": bad}),
                ("measures.on_hand", {"measures.on_hand.column": bad}), ("measures.on_hand", {"measures.on_hand.by": bad}),
                ("measures.on_hand", {"measures.on_hand.date_column": bad}),
                ("measures.on_hand.filter", {"measures.on_hand.filter": {bad: ["x"]}}),
                ("measures.on_hand.filter_range", {"measures.on_hand.filter_range": {bad: {"min_inclusive": 0}}}),
                ("ontology.class_column", {"ontology.class_column": bad}),
                ("gold[0] stock params.p", {"gold.0.params": {"p": {"values_of": f"part.{bad}"}}})):
            with self.subTest(place=place, changes=str(changes)):
                self.assertEqual(self.refused(changes), f"crosscheck.toml [{place}]: {NO_NAME.format(bad)}. {COLUMN_VIEW}")
        for place, changes in (
                ("source.output_schema", {"source.output_schema": bad}), (f"measures.{bad}", {f"measures.{bad}": {}}),
                (f"entities.{bad}", {f"entities.{bad}": {}}), (f"hierarchies.{bad}", {f"hierarchies.{bad}": {}}),
                ("measures.net.terms", {"measures.net": {"agg": "combine", "terms": {bad: 1, "on_hand": 1}}}),
                ("gold[0] stock", {"gold.0.map": {bad: "part.part_id", "on_hand": "m_on_hand.value"}}),
                ("gold[0] stock", {"gold.0.params": {bad: {"values": [1]}}}), ("gold[0] stock", {"gold.0.param_sets": [{bad: 1}]})):
            with self.subTest(place=place, changes=str(changes)):
                self.assertEqual(self.refused(changes), f"crosscheck.toml [{place}]: {NO_NAME.format(bad)}")

    def test_a_calculated_value_gets_the_way_out_and_an_empty_name_does_not(self):
        for value in ("outputQuantity", "number * 2", "수량"):
            with self.subTest(value=value):
                self.assertEqual(self.refused({"measures.on_hand.column": value}),
                                 f"crosscheck.toml [measures.on_hand]: {NO_NAME.format(value)}. {COLUMN_VIEW}")
        self.assertEqual(self.refused({"measures.on_hand.column": ""}), f"crosscheck.toml [measures.on_hand]: {NO_NAME.format('')}")
        self.assertEqual(self.refused({"hierarchies.has.quantity": "qty * 2"}),
                         "crosscheck.toml [hierarchies.has.quantity]: must be the name of a column (lower-case letters, digits and _); "
                         "leave the key out when every line counts as 1. If the column has another name, make a view that gives the "
                         "column such a name (or holds the calculated value) and name the view as the table of the entity")

    def test_a_bound_that_is_no_value(self):
        """A day that no calendar has is refused like a word is, and the message names the measure, the column and the bound."""
        def bounds(value) -> dict:
            return {"measures.on_hand.filter_range": {"qty": {"max_inclusive": value}}}

        for value in ("much", "2026-02-30", "2026-13-01", "2026-2-3", "inf", "", True, [1]):
            with self.subTest(value=value):
                self.assertEqual(self.refused(bounds(value)),
                                 "crosscheck.toml [measures.on_hand.filter_range.qty.max_inclusive]: a bound is a number, a number "
                                 'as text such as "0.50" or a day such as "2026-01-31"')
        for value in ("2026-02-28", "2028-02-29", "0.50", "-3", 5, 0.5):
            with self.subTest(value=value):
                bound = self.load(bounds(value)).measures["on_hand"].filter_range["qty"]["max_inclusive"]
                self.assertEqual(str(bound), str(value))

    # -- keys
    KEYS = {   # table -> (path in BASE, a misspelled key, some of its allowed keys, its required keys)
        "source": ("source", "schema", "dsn_env, owner_dsn_env, schemas", ()),
        "entities.part": ("entities.part", "keys", "table, key", ("table", "key")),
        "hierarchies.has": ("hierarchies.has", "max_depht", "edge, node, parent, child, quantity, max_depth",
                            ("edge", "node", "parent", "child")),
        "shapes[1]": ("shapes.1", "minimum", "id, target, path, class, min_exclusive", ("id", "target")),
        "measures.on_hand": ("measures.on_hand", "where", "entity, column, agg, by, filter", ("entity", "column", "agg", "by")),
        "cube": ("cube", "model_dir", "version, port, dsn_env", ()),
        "verify": ("verify", "sweep", "sweep_k, seed, mutation_operators", ()),
        "ontology": ("ontology", "class_colum", "iri, hierarchy, class_column", ()),
        "ontology.defined[0]": ("ontology.defined.0", "cls", "name, kind, class", ("name", "kind")),
        "gold[0] stock": ("gold.0", "zero_if_nul", "id, sql, key, cube_query, map, zero_if_null", ("sql", "key")),
    }

    def test_a_misspelled_key_is_answered_with_the_allowed_ones(self):
        for place, (path, key, allowed, _required) in self.KEYS.items():
            with self.subTest(place=place):
                text = self.refused({f"{path}.{key}": 1})
                self.assertTrue(text.startswith(f"crosscheck.toml [{place}]: unknown configuration key {key} (allowed: "), text)
                self.assertIn(allowed, text)
                self.assertNotIn("name, edge", text, "the name of a [table.<name>] entry is not a key")
                self.assertTrue(text.endswith(")"), text)
        text = self.refused({"verify.sweep": 1, "verify.sead": 7, "verify.SECRET": 1})
        self.assertIn("[verify]: unknown configuration keys sead, sweep (allowed: ", text)

    def test_a_missing_key_is_named(self):
        for place, (path, _key, _allowed, required) in self.KEYS.items():
            for key in required:
                with self.subTest(place=place, key=key):
                    self.assertEqual(self.refused({f"{path}.{key}": GONE}),
                                     f"crosscheck.toml [{place}]: missing required key(s): {key}")
        self.assertEqual(self.refused({"measures.on_hand": {}}),
                         "crosscheck.toml [measures.on_hand]: missing required key(s): entity, column, agg, by")
        self.assertEqual(self.refused({"gold.0.id": GONE}), "crosscheck.toml [gold[0] ?]: missing required key(s): id")

    def test_an_unusual_key_is_not_repeated(self):
        for key in (SECRET, "SECRET", "secret9"):
            with self.subTest(key=key):
                text = self.refused({"verify": {key: 1}})
                self.assertIn("[verify]: unknown configuration key (allowed: ", text)
                self.assertTrue(text.endswith(")"), text)
                self.assertNotIn("secret9", text)

    # -- types: the key is told with what it must hold. The value is not repeated, it can be anything
    WRONG = {"a string": (5, True, ["SECRET"], {"SECRET": 1}), "a string of the form schema.table": (5, ["SECRET"], "", "part", "a.b.c", "app.part."),
             "a list of strings": (5, True, "SECRET", [5], [["SECRET"]]),
             "a table of lists": (5, True, "SECRET", ["SECRET"]), "a table of strings": (5, True, "SECRET", ["SECRET"], {"raw": 5}),
             "a string or a list of strings": (5, True, [5], [["SECRET"]], {"SECRET": 1}), "a list": (5, True),
             "a number": (["SECRET"], {"SECRET": 1}),    # what CASES has for true and for a string stays
             "a table": (5, True, "SECRET", ["SECRET"]), "a list of tables": (5, True, "SECRET", ["SECRET"], {"SECRET": 1})}
    HOLDS = (   # the place, the path in BASE, and what each key there must hold
        ("source", "source", {"output_schema": "a string"}),
        ("entities.part", "entities.part", {"table": "a string of the form schema.table", "key": "a list of strings"}),
        ("hierarchies.has", "hierarchies.has", dict.fromkeys(("edge", "node", "parent", "child"), "a string")),
        ("shapes[0] known_child", "shapes.0", dict.fromkeys(("target", "path", "class"), "a string")),
        ("shapes[0]", "shapes.0", {"id": "a string"}),
        ("shapes[1] positive", "shapes.1", dict.fromkeys(("min_exclusive", "min_inclusive", "max_inclusive"), "a number")),
        ("measures.on_hand", "measures.on_hand", {**dict.fromkeys(("entity", "column", "by", "date_column", "node"), "a string"),
                                                  **dict.fromkeys(("filter", "filter_normalized"), "a table of lists")}),
        ("ontology", "ontology", {"hierarchy": "a string", "class_column": "a string", "classes": "a table of strings",
                                  "no_children": "a list of strings", "defined": "a list of tables"}),
        ("ontology.defined[0]", "ontology.defined.0", {"name": "a string"}),
        ("gold[0] stock", "gold.0", {"sql": "a string", "key": "a string or a list of strings", "cube_query": "a table",
                                     "map": "a table of strings", "zero_if_null": "a list of strings", "params": "a table",
                                     "param_sets": "a list of tables"}),
        ("gold[0]", "gold.0", {"id": "a string"}),
        ("gold[0] stock cube_query", "gold.0.cube_query", {"dimensions": "a list of strings", "measures": "a list of strings",
                                                           "timeDimensions": "a list of tables"}),
        ("gold[0] stock params.p", "gold.0.params.p", {"strata": "a list of strings", "values_of": "a string", "values": "a list"}),
    )

    def test_a_wrong_type_is_told_with_its_key_and_what_the_key_must_hold(self):
        for place, path, keys in self.HOLDS:
            for key, kind in keys.items():
                for value in self.WRONG[kind]:
                    with self.subTest(place=place, key=key, value=value):
                        self.assertEqual(self.refused({f"{path}.{key}": value}), f"crosscheck.toml [{place}]: {key} must be {kind}")
        for place, changes, text in (
                ("source", {"source.schemas": ["app", 5]}, "schemas must be a list of strings"),
                ("ontology.defined[0]", {"ontology.defined.0": {"name": "Pair", "kind": "contains_class", "class": ["SECRET"]}},
                 "class must be a string"),
                ("gold[0] stock params.p", {"gold.0.params.p": {"strata": ["top"], "hierarchy": ["SECRET"]}}, "hierarchy must be a string"),
                ("universes.u", {"decisions": {"calc": {"options": {"one": {}}}}, "universes": {"u": {"decisions": {"calc": ["SECRET"]}}}},
                 "decisions must be a table of strings"),
                ("gold[0] stock cube_query.timeDimensions[0]", {"gold.0.cube_query.timeDimensions": [{"dimension": 5}]},
                 "dimension must be a string")):
            with self.subTest(place=place, text=text):
                self.assertEqual(self.refused(changes), f"crosscheck.toml [{place}]: {text}")

    def test_a_key_that_is_text_instead_of_a_list_is_told_at_its_entity(self):
        """The name was read letter by letter, and the message sent the reader to the hierarchy or the shape."""
        for changes in ({"entities.part.key": "part_id"}, {"entities.part.key": "Part-Id"},
                        {"hierarchies": {}, "ontology": {}, "entities.part.key": "part_id"}):
            with self.subTest(changes=changes):
                self.assertEqual(self.refused(changes), "crosscheck.toml [entities.part]: key must be a list of strings")

    def test_what_was_loaded_before_is_still_loaded(self):
        for changes in ({"entities.stock.key": "place"}, {"entities.part.key": "k"}, {"entities.part.key": {"part_id": 1}},
                        {"gold.0.key": ["part_id"]}, {"shapes.0.sql_violation": 5}, {"measures.on_hand.date_column": False},
                        {"measures.on_hand.node": 0}, {"measures.on_hand.filter": {"place": ["MAIN", 5]}}, {"ontology": 0},
                        {"ontology.class_column": []}, {"ontology.classes": [["raw", "Raw"], ["made", "Made"]]},
                        {"ontology.no_children": ""}, {"ontology.defined": ""}, {"ontology.defined.0.class": 5},
                        {"gold.0.params": 0}, {"gold.0.params": {"p": {"values": "abc"}}}, {"gold.0.param_sets": ""},
                        {"gold.0.params": {"p": {"values": [1], "hierarchy": 5}}}, {"gold.0.cube_query.filters": "none"}):
            with self.subTest(changes=changes):
                self.load(changes)
        self.assertEqual(self.load({"entities.stock.key": "place"}).entities["stock"].key, ["p", "l", "a", "c", "e"])

    def test_a_right_type_with_a_wrong_text_keeps_its_message(self):
        for changes, text in (
                ({"measures.on_hand.column": "On Hand"},
                 f"crosscheck.toml [measures.on_hand]: {NO_NAME.format('On Hand')}. {COLUMN_VIEW}"),
                ({"entities.part.key": ["Part"]}, f"crosscheck.toml [entities.part]: {NO_NAME.format('Part')}. {COLUMN_VIEW}"),
                ({"entities.Part": {"table": 5, "key": 5}}, f"crosscheck.toml [entities.Part]: {NO_NAME.format('Part')}"),
                ({"measures.on_hand.filter": {"place": "MAIN"}},
                 "crosscheck.toml [measures.on_hand]: filter 'place' needs a non-empty list of values"),
                ({"hierarchies.has.node": "line"}, "crosscheck.toml [hierarchies.has]: the node entity needs a single-column key"),
                ({"gold.0.key": "on_order"}, "crosscheck.toml [gold[0] stock]: column 'on_order' is not in map")):
            with self.subTest(changes=changes):
                self.assertEqual(self.refused(changes), text)

    # -- the file of --config-new and --blast-radius (config.load_other)
    def told(self, raw: dict) -> str:
        other = self.path.with_name("other.toml")
        other.write_text("".join(f"{json.dumps(key)} = {toml(value)}\n" for key, value in raw.items()), encoding="utf-8")
        try:
            config.load_other(other, "--config-new", "impact")
        except StageError as refusal:
            return f"{refusal}\n{refusal.next_action}"
        return ""

    def test_a_second_file_shows_no_value_and_no_unusual_name_wherever_they_stand(self):
        """Each value of a complete file becomes an address with a password, or a number. Each name becomes the address, or too long."""
        base, refused = changed(COMPLETE), 0
        self.assertEqual(self.told(base), "")
        for (*parents, key), _value in config._walk(base):
            for new, is_name in ((SECRET, False), (739155, False), (SECRET, True), ("secret" * 12, True)):
                raw = table = copy.deepcopy(base)
                for part in parents:
                    table = table[part]
                if not is_name:
                    table[key] = new
                elif isinstance(key, str):
                    table[new] = table.pop(key)
                with self.subTest(place=(*parents, key), new=new, is_name=is_name):
                    said = self.told(raw)
                    refused += bool(said)
                    self.assertNotRegex(said, "(?i)secret|739155|crosscheck.toml")
                    self.assertRegex(said, r"\A(--config-new other\.toml.*\ncorrect .*--config-new other\.toml, then rerun impact)?\Z")
        self.assertGreater(refused, 500)

    def test_a_second_file_names_a_place_that_an_override_is_named_after(self):
        self.assertEqual(self.told(changed({**COMPLETE, "hierarchies.has.max_depth": 99})),
                         "--config-new other.toml [hierarchies.has.max_depth]: must be an integer 1..64\n"
                         "correct [hierarchies.has.max_depth] of --config-new other.toml, then rerun impact")

    # -- outside the file
    def test_refusals_of_a_loaded_configuration(self):
        cfg = self.load({})
        for call, wanted in ((lambda: config.load_data_rules(cfg), "crosscheck.toml [data_rules]: is not configured"),
                             (lambda: config.with_universe(cfg, "other"), "crosscheck.toml [universes]: unknown universe 'other'")):
            with self.assertRaises(StageError) as caught:
                call()
            self.assertTrue(str(caught.exception).startswith(wanted), str(caught.exception))
            self.assertEqual(caught.exception.exit_code, EXIT_CONFIG)


if __name__ == "__main__":
    unittest.main()
