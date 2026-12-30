"""Actual PostgreSQL AST comparisons; optional parser is never faked by regex."""
import copy
import importlib.util
import json
from pathlib import Path
import re
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import pgfixture
from semantic_crosscheck import sql_structure


ROOT = Path(__file__).resolve().parents[1]
SQL = 'SELECT part_id, sum(qty) FROM sxc_demo.sales_order WHERE ordered_at >= $1 AND ordered_at < $2 GROUP BY part_id'


def expectation():
    return {'version': 1, 'relation': {'schema': 'sxc_demo', 'name': 'sales_order'},
            'select': [{'column': 'part_id'}, {'aggregate': 'sum', 'column': 'qty'}],
            'group_by': ['part_id'], 'where': [
                {'column': 'ordered_at', 'op': '>=', 'value': {'parameter': 1}},
                {'column': 'ordered_at', 'op': '<', 'value': {'parameter': 2}}]}


class EnvironmentTest(unittest.TestCase):
    def test_missing_parser_never_passes(self):
        with patch.object(sql_structure, '_parser', return_value=None):
            result = sql_structure.evaluate(SQL, expectation())
        self.assertEqual(result.status, 'not_run')
        self.assertEqual(result.checks[0].detail['reason'], 'parser_unavailable')

    def test_actual_missing_import_and_incompatible_parser_are_unavailable(self):
        with patch.dict(sys.modules, {'pglast': None}):
            self.assertIsNone(sql_structure._parser())
        for version, pg_version in [('v8.7', (18, 3)), ('v7.21', (17, 7)), (sql_structure.PGLAST_VERSION, (18, 3))]:
            fake = SimpleNamespace(__version__=version, parser=SimpleNamespace(
                get_postgresql_version=lambda: pg_version))
            with self.subTest(version=version, postgres=pg_version), patch.dict(sys.modules, {'pglast': fake}):
                self.assertIsNone(sql_structure._parser())


@unittest.skipUnless(importlib.util.find_spec('pglast'), 'optional PostgreSQL AST parser not installed')
class SqlStructureTest(unittest.TestCase):
    def evaluate(self, sql=SQL, expected=None):
        return sql_structure.evaluate(sql, expectation() if expected is None else expected)

    def test_real_parser_matches_explicit_structure_and_redacts(self):
        result = self.evaluate()
        self.assertEqual(result.status, 'pass')
        self.assertEqual([c.id for c in result.checks], ['relation', 'selection', 'grouping', 'predicates'])
        raw = json.dumps(result.to_dict())
        for private in ('sales_order', 'ordered_at', 'part_id', 'qty', SQL):
            self.assertNotIn(private, raw)
        self.assertTrue(result.not_proven)

    def test_wrong_aggregate_grain_population_and_predicate_fail(self):
        for sql in (SQL.replace('sum(qty)', 'count(qty)'),
                    SQL.replace('GROUP BY part_id', 'GROUP BY ordered_at'),
                    SQL.replace('sales_order', 'stock'),
                    SQL.replace('ordered_at < $2', 'ordered_at <= $2'),
                    SQL.replace('ordered_at < $2', 'ordered_at < $3')):
            with self.subTest(sql=sql):
                self.assertEqual(self.evaluate(sql).status, 'fail')

    def test_between_cannot_match_half_open_range(self):
        sql = SQL.replace('ordered_at >= $1 AND ordered_at < $2', 'ordered_at BETWEEN $1 AND $2')
        self.assertEqual(self.evaluate(sql).status, 'fail')
        doc = expectation()
        doc['where'] = [{'column': 'ordered_at', 'op': 'between',
                         'lower': {'parameter': 1}, 'upper': {'parameter': 2}}]
        self.assertEqual(self.evaluate(sql, doc).status, 'pass')

    def test_predicate_conjunction_order_is_irrelevant(self):
        sql = SQL.replace('ordered_at >= $1 AND ordered_at < $2', 'ordered_at < $2 AND ordered_at >= $1')
        self.assertEqual(self.evaluate(sql).status, 'pass')

    def test_literals_are_typed_and_never_returned(self):
        doc = {'version': 1, 'relation': {'name': 'stock'}, 'select': [{'column': 'qty'}],
               'group_by': [], 'where': [{'column': 'qty', 'op': '=', 'value': {'literal': 'private-canary'}}]}
        result = self.evaluate("SELECT qty FROM stock WHERE qty = 'private-canary'", doc)
        self.assertEqual(result.status, 'pass')
        self.assertNotIn('private-canary', json.dumps(result.to_dict()))
        doc['where'][0]['value'] = {'literal': True}
        self.assertEqual(self.evaluate('SELECT qty FROM stock WHERE qty = 1', doc).status, 'fail')

    def test_supported_zero_negative_and_count_star(self):
        doc = {'version': 1, 'relation': {'name': 'stock'}, 'select': [{'aggregate': 'count', 'column': '*'}],
               'group_by': [], 'where': [{'column': 'qty', 'op': '>=', 'value': {'literal': -1}},
                                      {'column': 'qty', 'op': '<>', 'value': {'literal': 0}}]}
        self.assertEqual(self.evaluate('SELECT count(*) FROM stock WHERE qty >= -1 AND qty <> 0', doc).status, 'pass')

    def test_unrecognized_sql_is_not_run_never_partial_pass(self):
        statements = [
            'WITH s AS (SELECT * FROM stock) SELECT qty FROM s',
            'SELECT qty FROM stock s', 'SELECT s.qty FROM stock s',
            'SELECT qty FROM stock JOIN part USING (part_id)',
            'SELECT qty::int FROM stock', 'SELECT qty FROM stock WHERE qty = 1 OR qty = 2',
            'SELECT qty FROM stock ORDER BY qty', 'SELECT qty FROM stock LIMIT 1',
            'SELECT DISTINCT qty FROM stock', 'SELECT sum(DISTINCT qty) FROM stock',
            'SELECT sum(qty) FILTER (WHERE qty > 0) FROM stock',
            'SELECT sum(qty) OVER () FROM stock', 'SELECT qty FROM ONLY stock',
            'SELECT qty FROM stock UNION SELECT qty FROM stock',
            'SELECT qty FROM stock; DELETE FROM stock', 'SELECT qty FROM stock WHERE qty IS NULL',
            "SELECT qty FROM stock WHERE qty = 1.25", 'SELECT qty FROM stock GROUP BY 1',
            "SELECT qty FROM stock WHERE qty = '2026-01-01'::date",
        ]
        for sql in statements:
            with self.subTest(sql=sql):
                result = self.evaluate(sql)
                self.assertEqual(result.status, 'not_run')
                self.assertFalse(any(c.status == 'pass' for c in result.checks))

    def test_invalid_syntax_is_sanitized_not_run(self):
        result = self.evaluate('SELECT private-canary FROM')
        self.assertEqual(result.status, 'not_run')
        self.assertNotIn('private-canary', json.dumps(result.to_dict()))

    def test_incomplete_expectation_requires_clarification(self):
        doc = expectation()
        del doc['where']
        result = self.evaluate(expected=doc)
        self.assertEqual(result.status, 'not_run')
        self.assertEqual(result.checks[0].detail['reason'], 'needs_clarification')

    def test_unknown_or_ill_typed_expectation_is_invalid(self):
        cases = []
        for field, value in [('version', True), ('group_by', 'part_id'), ('where', None),
                             ('select', []), ('unexpected', 'private-canary')]:
            doc = expectation()
            doc[field] = value
            cases.append(doc)
        doc = expectation()
        doc['where'][0]['value']['parameter'] = True
        cases.append(doc)
        for doc in cases:
            with self.subTest(doc=doc):
                self.assertEqual(self.evaluate(expected=doc).status, 'error')

    def test_bounded_sql_and_expectation(self):
        self.assertEqual(self.evaluate(SQL + ' ' * (64 * 1024)).status, 'error')
        doc = expectation()
        doc['where'] = doc['where'] * 10001
        self.assertEqual(self.evaluate(expected=doc).status, 'error')


# the words of the first paragraph of docs/sql-structure.md and SQL that has them
REFUSED = {
    'WITH': 'WITH s AS (SELECT qty FROM stock) SELECT qty FROM s', 'joins': 'SELECT qty FROM stock JOIN part USING (part_id)',
    'subqueries': 'SELECT qty FROM (SELECT qty FROM stock) s', 'UNION': 'SELECT qty FROM stock UNION SELECT qty FROM stock',
    'set operations': 'SELECT qty FROM stock EXCEPT SELECT qty FROM stock', 'table aliases': 'SELECT qty FROM stock AS s',
    'qualified columns': 'SELECT stock.qty FROM stock', 'SELECT *': 'SELECT * FROM stock', 'expressions': 'SELECT qty + 1 FROM stock',
    'functions other than': 'SELECT upper(part_id) FROM stock', 'of one column': 'SELECT sum(qty * 2) FROM stock',
    'FILTER': 'SELECT sum(qty) FILTER (WHERE qty > 0) FROM stock', 'OVER': 'SELECT sum(qty) OVER () FROM stock',
    'DISTINCT': 'SELECT DISTINCT qty FROM stock', 'HAVING': 'SELECT part_id FROM stock GROUP BY part_id HAVING sum(qty) > 0',
    'ORDER BY': 'SELECT qty FROM stock ORDER BY qty', 'LIMIT': 'SELECT qty FROM stock LIMIT 1',
    'OR': 'SELECT qty FROM stock WHERE qty = 1 OR qty = 2', 'NOT': 'SELECT qty FROM stock WHERE NOT qty = 1',
    'IN': 'SELECT qty FROM stock WHERE qty IN (1, 2)', 'LIKE': "SELECT qty FROM stock WHERE part_id LIKE 'A%'",
    'IS NULL': 'SELECT qty FROM stock WHERE qty IS NULL', 'left side is not a column': 'SELECT qty FROM stock WHERE 1 = qty',
    'decimal': 'SELECT qty FROM stock WHERE qty = 1.5', 'NULL and typed literals': 'SELECT qty FROM stock WHERE qty = NULL',
    'typed literals': "SELECT qty FROM stock WHERE day = DATE '2026-01-01'", 'every cast': 'SELECT qty FROM stock WHERE qty::int = 1',
    'length or precision': 'SELECT qty FROM stock WHERE qty = CAST($1 AS numeric(10,2))',
}


@unittest.skipUnless(importlib.util.find_spec('pglast'), 'optional PostgreSQL AST parser not installed')
class GoldSqlTest(unittest.TestCase):
    """Gold SQL as people write it: an output name, :name parameters and casts of them."""

    def setUp(self):
        self.sql = (ROOT / 'demo/gold/q05_firm_window.sql').read_text(encoding='utf-8')
        self.expected = json.loads((ROOT / 'examples/sql-structure/q05-firm-window.expect.json').read_text(encoding='utf-8'))

    def evaluate(self, *changes, expected=None):
        sql = self.sql
        for old, new in changes:
            self.assertIn(old, sql)
            sql = sql.replace(old, new)
        return sql_structure.evaluate(sql, self.expected if expected is None else expected)

    @staticmethod
    def failed(result):
        return [check.id for check in result.checks if check.status == 'fail']

    def without(self, key):
        """The expectation without one of its optional entries."""
        doc = copy.deepcopy(self.expected)
        for item in [*doc['select'], doc['where'][1]['lower'], doc['where'][1]['upper']]:
            item.pop(key, None)
        return doc

    def test_the_gold_files_of_the_demo_that_are_accepted(self):
        found = {path.stem: sql_structure.evaluate(path.read_text(encoding='utf-8'), self.expected).status
                 for path in sorted((ROOT / 'demo/gold').glob('*.sql'))}
        self.assertEqual(found, {'q01_explosion': 'not_run', 'q02_where_used': 'not_run', 'q03_stock': 'not_run',
                                 'q04_depth_histogram': 'not_run', 'q05_firm_window': 'pass'})

    def test_the_first_paragraph_of_the_page_says_what_is_refused_and_which_gold_file_is_accepted(self):
        paragraph = ' '.join((ROOT / 'docs/sql-structure.md').read_text(encoding='utf-8').split('\n\n')[1].split())
        for words, sql in REFUSED.items():
            with self.subTest(words=words):
                self.assertRegex(paragraph, rf'(?<!\w){re.escape(words)}(?!\w)')
                self.assertTrue(sql_structure._parser()(sql), 'PostgreSQL reads it')
                result = sql_structure.evaluate(sql, self.expected)
                self.assertEqual([check.detail['reason'] for check in result.checks], ['unsupported_or_invalid_sql'])
        accepted = [path.name for path in sorted((ROOT / 'demo/gold').glob('*.sql'))
                    if sql_structure.evaluate(path.read_text(encoding='utf-8'), self.expected).status == 'pass']
        self.assertEqual(re.findall(r'\w+\.sql', paragraph), accepted)

    def test_a_mistake_in_the_accepted_gold_file_fails(self):
        for check, old, new in (
                ('relation', 'sxc_demo.sales_order', 'sxc_demo.sales_order_old'),
                ('selection', 'sum(qty_open)', 'sum(qty_total)'),
                ('selection', 'sum(qty_open)', 'max(qty_open)'),
                ('selection', 'AS firm_open', 'AS open_qty'),
                ('selection', 'AS firm_open', ''),
                ('grouping', 'GROUP BY part_id', 'GROUP BY part_id, status'),
                ('predicates', "'FIRM'", "'PLANNED'"),
                ('predicates', "status = 'FIRM' AND ", ''),
                ('predicates', 'BETWEEN CAST(:date_from AS date) AND', '>= CAST(:date_from AS date) AND due_date <'),
                ('predicates', ':date_to', ':date_until'),
                ('predicates', 'CAST(:date_from AS date) AND CAST(:date_to AS date)',
                 'CAST(:date_to AS date) AND CAST(:date_from AS date)'),
                ('predicates', 'CAST(:date_to AS date)', 'CAST(:date_to AS timestamp)'),
                ('predicates', 'CAST(:date_to AS date)', ':date_to')):
            with self.subTest(new=new):
                result = self.evaluate((old, new))
                self.assertEqual(self.failed(result), [check])

    def test_an_output_name_without_an_expectation_is_reported_as_not_compared(self):
        plain = self.without('as')
        result = self.evaluate(expected=plain)
        self.assertEqual(result.status, 'pass')
        self.assertTrue(result.not_proven[-1].endswith('gives them no "as": 2.'), result.not_proven)
        self.assertNotIn('firm_open', json.dumps(result.to_dict()))
        for changes in ([(' AS firm_open', '')], [('SELECT part_id,', 'SELECT part_id AS part_id,'), (' AS firm_open', ' AS sum')]):
            with self.subTest(changes=changes):   # PostgreSQL gives these names itself
                result = self.evaluate(*changes, expected=plain)
                self.assertEqual((result.status, len(result.not_proven)), ('pass', 1))
        doc = copy.deepcopy(self.expected)
        doc['select'] = [{'column': 'part_id', 'as': 'part_id'}, {'aggregate': 'sum', 'column': 'qty_open', 'as': 'sum'}]
        self.assertEqual(self.evaluate((' AS firm_open', ''), expected=doc).status, 'pass')

    def test_a_group_by_that_could_mean_an_output_name_is_refused(self):
        sql = 'SELECT part_id AS location_id, sum(qty) AS total FROM stock GROUP BY location_id'
        doc = {'version': 1, 'relation': {'name': 'stock'}, 'group_by': ['location_id'], 'where': [],
               'select': [{'column': 'part_id'}, {'aggregate': 'sum', 'column': 'qty'}]}
        self.assertEqual(sql_structure.evaluate(sql, doc).status, 'not_run')
        self.assertEqual(self.failed(sql_structure.evaluate(sql.replace('GROUP BY location_id', 'GROUP BY part_id'), doc)), ['grouping'])

    def test_a_cast_that_the_expectation_does_not_name_fails_and_says_so(self):
        result = self.evaluate(expected=self.without('cast'))
        self.assertEqual([(check.id, check.detail['reason']) for check in result.checks if check.status == 'fail'],
                         [('predicates', 'cast_mismatch')])
        self.assertIn('"cast"', result.next_safe_action)
        wrong = self.evaluate(("'FIRM'", "'PLANNED'"), expected=self.without('cast'))
        self.assertEqual(wrong.checks[-1].detail['reason'], 'structure_mismatch')
        self.assertEqual(self.evaluate(('CAST(:date_from AS date)', ':date_from'), ('CAST(:date_to AS date)', ':date_to'),
                                       expected=self.without('cast')).status, 'pass')

    def test_one_type_has_many_spellings(self):
        for sql_type, name, same in (('date', 'date', True), ('pg_catalog.date', 'date', True), ('timestamptz', 'timestamp with time zone', True),
                                     ('timestamp', 'timestamp without time zone', True), ('integer', 'int4', True), ('int8', 'bigint', True),
                                     ('double precision', 'float8', True), ('erp.part_code', 'erp.part_code', True), ('"Code"', '"Code"', True),
                                     ('timestamptz', 'timestamp', False), ('"Code"', 'code', False), ('erp.part_code', 'part_code', False)):
            doc = {'version': 1, 'relation': {'name': 'stock'}, 'select': [{'column': 'qty'}], 'group_by': [],
                   'where': [{'column': 'qty', 'op': '=', 'value': {'parameter': 'x', 'cast': name}}]}
            for value in (f'CAST(:x AS {sql_type})', f':x::{sql_type}'):
                with self.subTest(value=value, name=name):
                    result = sql_structure.evaluate(f'SELECT qty FROM stock WHERE qty = {value}', doc)
                    self.assertEqual(result.status, 'pass' if same else 'fail')

    def test_a_colon_in_a_string_a_comment_or_a_cast_is_no_parameter(self):
        doc = {'version': 1, 'relation': {'name': 'stock'}, 'select': [{'column': 'qty'}], 'group_by': [],
               'where': [{'column': 'part_id', 'op': '=', 'value': {'literal': '\ud488\ubc88 :kept'}},
                         {'column': 'qty', 'op': '>=', 'value': {'parameter': 'low'}},
                         {'column': 'qty', 'op': '<', 'value': {'parameter': 'low'}},
                         {'column': 'line', 'op': '=', 'value': {'parameter': 'end'}}]}
        sql = ("-- it's \ud488\ubc88 :one\nSELECT qty /* 10:30 ' /* :two */ */ FROM stock "
               "WHERE part_id = '\ud488\ubc88 :kept' AND qty >= :low AND qty<:low AND line=:end")
        self.assertEqual(sql_structure.evaluate(sql, doc).status, 'pass')
        self.assertEqual(self.failed(sql_structure.evaluate(sql.replace('qty<:low', 'qty<:high'), doc)), ['predicates'])
        doc['where'][1]['value'] = {'parameter': 1}   # a number is no name
        self.assertEqual(self.failed(sql_structure.evaluate(sql, doc)), ['predicates'])

    def test_what_is_still_refused(self):
        for old, new in (('CAST(:date_from AS date)', '$1'), ('CAST(:date_from AS date)', ": date_from"), (':date_from', ':"date_from"'),
                         ('CAST(:date_from AS date)', "CAST('2026-01-01' AS date)"), ('CAST(:date_from AS date)', "DATE '2026-01-01'"),
                         ('CAST(:date_from AS date)', 'CAST(CAST(:date_from AS text) AS date)'), ('CAST(:date_from AS date)', 'CAST(due_date AS date)'),
                         ('AS date) AND', 'AS timestamp(0)) AND'), ('AS date) AND', 'AS date[]) AND'), ('CAST(:date_from AS date)', '(:date_from + 1)'),
                         ('sum(qty_open)', 'sum(qty_open)::int'), ('sum(qty_open)', 'coalesce(sum(qty_open), 0)'), ('part_id,', 'part_id::text,'),
                         ('sales_order', 'sales_order AS o'), ('GROUP BY part_id', 'GROUP BY part_id HAVING sum(qty_open) > 0'),
                         ('GROUP BY part_id', 'GROUP BY part_id ORDER BY firm_open'), ("status = 'FIRM'", "status IN ('FIRM')")):
            with self.subTest(new=new):
                result = self.evaluate((old, new))
                self.assertEqual([(check.status, check.detail['reason']) for check in result.checks],
                                 [('not_run', 'unsupported_or_invalid_sql')])
                self.assertIn('docs/sql-structure.md', result.next_safe_action)

    def test_a_wrong_entry_of_the_expectation_is_an_error(self):
        def wrong(change):
            doc = copy.deepcopy(self.expected)
            change(doc['select'][1], doc['where'][0]['value'], doc['where'][1]['lower'])
            return doc
        for change in (lambda item, literal, lower: item.update({'as': ''}), lambda item, literal, lower: item.update({'as': None}),
                       lambda item, literal, lower: item.update({'as': 'x' * 64}), lambda item, literal, lower: literal.update({'cast': 'text'}),
                       lambda item, literal, lower: lower.update({'cast': None}), lambda item, literal, lower: lower.update({'cast': ''}),
                       lambda item, literal, lower: lower.update({'cast': 'date), CAST(NULL AS date'}),
                       lambda item, literal, lower: lower.update({'cast': 'varchar(10)'}), lambda item, literal, lower: lower.update({'cast': 'date date'}),
                       lambda item, literal, lower: lower.update({'cast': '"date'}), lambda item, literal, lower: lower.update({'parameter': ''}),
                       lambda item, literal, lower: lower.update({'parameter': ':date_from'}), lambda item, literal, lower: lower.update({'parameter': '1'}),
                       lambda item, literal, lower: lower.update({'parameter': None}), lambda item, literal, lower: lower.update({'as': 'x'})):
            doc = wrong(change)
            with self.subTest(doc=doc):
                self.assertEqual(self.evaluate(expected=doc).status, 'error')
