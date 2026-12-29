import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from pg8000.exceptions import InterfaceError

import pgfixture  # adds scripts to sys.path
from semantic_crosscheck import compare, console, expect, stage_verify
from semantic_crosscheck.result import Result
from test_compare_unit import FakeClient, FakeConn, FakePs, demo_cfg, gold_of

SECRET = 'SECRET-ROW-VALUE'


class MetadataPs(FakePs):
    def run(self, **params):
        self.conn.calls.append(('execute', params))
        self.columns = self.conn.metadata
        return self.conn.data


class MetadataConn(FakeConn):
    def __init__(self, metadata, data):
        super().__init__()
        self.metadata, self.data = metadata, data

    def prepare(self, sql):
        self.calls.append(('prepare', sql))
        return MetadataPs(self)


def metadata(*names):
    return [{'name': name} for name in names]


class GoldMetadataTest(unittest.TestCase):
    def setUp(self):
        self.cfg = demo_cfg()
        self.gold = gold_of(self.cfg, 'q04_depth_histogram')

    def assert_rejected(self, cols, rows):
        conn = MetadataConn(cols, rows)
        client = FakeClient(data=[{'has_component_closure.max_depth': 1,
                                   'has_component_closure.pairs': 3}] if rows else [])
        result = compare.run_binding(conn, client, self.cfg, self.gold, {})
        self.assertFalse(result['pass'])
        self.assertEqual(compare.status(result), 'error')
        self.assertEqual(result['side'], 'gold')
        self.assertNotIn(SECRET, json.dumps(result))
        self.assertEqual(client.queries, [])
        self.assertIn(('close', None), conn.calls)
        self.assertEqual(conn.statements()[-1], 'ROLLBACK')

    def test_duplicate_labels_cannot_overwrite_a_value_and_pass(self):
        self.assert_rejected(metadata('max_depth', 'pairs', 'pairs'), [(1, SECRET, 3)])

    def test_missing_mapped_column_with_zero_rows_is_error(self):
        self.assert_rejected(metadata('max_depth'), [])

    def test_the_missing_mapped_columns_are_named(self):
        """Only `error=GoldMetadataError` was printed, a class name that stands in no page."""
        for cols, missing, said in ((('max_depth', 'extra'), ['pairs'], 'returns no column pairs, which map names. Give the column '
                                     'that name in the SELECT (... AS pairs), or correct map'),
                                    (('Pairs',), ['max_depth', 'pairs'], 'returns no columns max_depth, pairs, which map names.')):
            result = compare.run_binding(MetadataConn(metadata(*cols), [(SECRET,) * len(cols)]), FakeClient(), self.cfg, self.gold, {})
            self.assertEqual((result['error'], result['gold_columns_missing']), ('GoldMetadataError', missing))
            self.assertIn(said, compare.names_action(result, 'gold[3] q04_depth_histogram'))
            self.assertNotIn(SECRET, json.dumps(result))

    def test_other_faults_of_the_result_name_no_column(self):
        for cols, rows in ((metadata('max_depth', 'pairs', 'pairs'), [(1, SECRET, 3)]), (metadata('max_depth', 'pairs'), [(SECRET,)])):
            result = compare.run_binding(MetadataConn(cols, rows), FakeClient(), self.cfg, self.gold, {})
            self.assertEqual(result, {'pass': False, 'side': 'gold', 'error': 'GoldMetadataError'})
            self.assertEqual(compare.names_action(result, 'gold[3] q04_depth_histogram'), '')

    def test_invalid_metadata_is_error(self):
        for cols in (None, [], 'bad', [None], [{}], metadata('max_depth', ''),
                     metadata('max_depth', '  '), metadata('max_depth', 42)):
            with self.subTest(cols=cols):
                self.assert_rejected(cols, [])

    def test_wrong_row_width_is_error_without_exposing_values(self):
        for rows in ([(SECRET,)], [(1, 3, SECRET)], [None], ['bad']):
            with self.subTest(rows=rows):
                self.assert_rejected(metadata('max_depth', 'pairs'), rows)

    def test_valid_rows_allow_distinct_extra_column(self):
        conn = MetadataConn(metadata('max_depth', 'pairs', 'extra'), [(1, 3, 'x')])
        self.assertEqual(compare.gold_rows(conn, self.cfg, self.gold, {}),
                         [{'max_depth': 1, 'pairs': 3, 'extra': 'x'}])
        self.assertIn(('close', None), conn.calls)
        self.assertEqual(conn.statements()[-1], 'ROLLBACK')

    def test_valid_empty_result_passes(self):
        conn = MetadataConn(metadata('max_depth', 'pairs'), [])
        result = compare.run_binding(conn, FakeClient(), self.cfg, self.gold, {})
        self.assertTrue(result['pass'])
        self.assertTrue(result['empty'])
        self.assertIn(('close', None), conn.calls)
        self.assertEqual(conn.statements()[-1], 'ROLLBACK')


class ParameterNameTest(unittest.TestCase):
    """A parameter that the entry does not declare is told by name, with the reading of the driver itself."""

    def run_sql(self, sql, params=None, cube_query=None, param_sets=()):
        cfg = demo_cfg()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'q.sql'
            path.write_text(sql, encoding='utf-8')
            gold = replace(gold_of(cfg, 'q04_depth_histogram'), sql=str(path), param_sets=list(param_sets))
            if cube_query:
                gold.cube_query = {**gold.cube_query, **cube_query}
            conn = MetadataConn(metadata('max_depth', 'pairs'), [])
            return conn, compare.run_binding(conn, FakeClient(), cfg, gold, {'part_class': SECRET} if params is None else params)

    def test_an_undeclared_parameter_of_the_gold_sql_is_named(self):
        for sql in ('SELECT 1 WHERE a = :part_clas', "SELECT ':part_class', b::text WHERE a = :part_class AND c = :part_clas"):
            conn, result = self.run_sql(sql)
            self.assertEqual(result, {'pass': False, 'side': 'gold', 'error': 'UnboundParameter', 'parameter': 'part_clas'})
            self.assertEqual(conn.calls, [], 'nothing is sent')
        self.assertEqual(compare.names_action(result, 'gold[2] q03_stock'),
                         'gold[2] q03_stock: its gold SQL uses the parameter :part_clas, which the entry does not declare. Correct '
                         'the name in the gold SQL, or declare it under params or param_sets')

    def test_an_undeclared_parameter_of_cube_query_is_named(self):
        _conn, result = self.run_sql('SELECT 1', cube_query={'filters': [{'member': 'a.b', 'values': [':part_clas']}]})
        self.assertEqual((result['side'], result['error'], result['parameter']), ('cube', 'UnboundParameter', 'part_clas'))
        self.assertIn('its cube_query uses the parameter :part_clas', compare.names_action(result, 'gold[2] q03_stock'))

    def test_a_name_that_only_some_param_sets_lack_is_corrected_there(self):
        """A typo in one of six param_sets was told as a parameter that the entry does not declare: "correct the gold SQL"."""
        def said(places, sql='SELECT 1 WHERE a = :until', cube_query=None):
            sets = [{'since': SECRET, 'untill' if j in places else 'until': SECRET} for j in range(6)]
            _conn, result = self.run_sql(sql, sets[places[0]], cube_query, param_sets=sets)
            self.assertNotIn(SECRET, json.dumps(result))
            sweep = stage_verify._Sweep()
            sweep.add(places[0], result)
            self.assertEqual({**result, **sweep.detail()}.get('param_sets_without'), result.get('param_sets_without'))
            return result, compare.names_action(sweep.detail(), 'gold[4] q05')
        result, action = said([1])
        self.assertEqual((result['parameter'], result['param_sets_without']), ('until', [1]))
        self.assertEqual(action, 'gold[4] q05: its gold SQL uses the parameter :until, which param_sets[1] does not have, although '
                                 'other entries of param_sets do. Write the same names in every entry of param_sets')
        self.assertIn(':until, which param_sets[0], param_sets[4] do not have', said([0, 4])[1])
        result, action = said([1], 'SELECT 1', {'filters': [{'member': 'a.b', 'values': [':until']}]})
        self.assertEqual((result['side'], result['param_sets_without']), ('cube', [1]))
        self.assertIn('its cube_query uses the parameter :until, which param_sets[1] does not have', action)
        result, action = said([0, 1, 2, 3, 4, 5])                   # no entry has it: the name in the SQL may be the wrong one
        self.assertNotIn('param_sets_without', result)
        self.assertIn(':until, which the entry does not declare. Correct the name in the gold SQL', action)

    def test_an_array_slice_is_left_to_the_server(self):
        """The driver reads [1:2] as the parameter :2, but no name in the entry could help, and 2 is a number of the SQL."""
        for text in ('(ARRAY[1,2])[1:2]', '(ARRAY[1,2])[:2]', 'a[1:2x]'):
            conn, result = self.run_sql(f'SELECT {text} WHERE a = :part_class')
            self.assertTrue(result['pass'], 'the check of the names does not stop it')
            self.assertNotEqual(conn.calls, [])
        self.assertEqual(self.run_sql('SELECT (ARRAY[1,2])[1:2] WHERE a = :part_clas')[1]['parameter'], 'part_clas')
        self.assertEqual(self.run_sql('SELECT 1 WHERE a = :part_class2 OR b = :부품2')[1]['parameter'], 'part_class2')

    def test_casts_strings_comments_and_unused_parameters_are_no_mistake(self):
        for sql in ('SELECT a::text, b :: date WHERE c = :part_class', "SELECT ':part_clas', E'\\':part_clas', $$ :part_clas $$",
                    'SELECT 1 -- :part_clas\n/* :part_clas */', 'SELECT 1 AS ":part_clas"', 'SELECT 1'):
            with self.subTest(sql):
                self.assertTrue(self.run_sql(sql)[1]['pass'])

    def test_a_text_behind_a_colon_is_not_repeated(self):
        """psql's :'name' is no parameter for the driver: what stands there can be a value."""
        _conn, result = self.run_sql(f"SELECT 1 WHERE a = :'{SECRET}'")
        self.assertEqual(result, {'pass': False, 'side': 'gold', 'error': 'InterfaceError'})

    def test_a_lost_connection_keeps_the_general_step(self):
        res = Result('verify')
        res.add('v1:q03_stock', 'error', 'gold[2] q03_stock', side='gold', **compare.error_detail(InterfaceError('network error')))
        self.assertEqual(res.checks[0].detail, {'side': 'gold', 'error': 'InterfaceError'})
        self.assertIn('v1:q03_stock could not run (InterfaceError): fix the gold SQL', stage_verify._next_action(res))

    def test_verify_and_expect_say_it(self):
        _conn, result = self.run_sql('SELECT 1 WHERE a = :part_clas')
        sweep = stage_verify._Sweep()
        for j in range(3):
            sweep.add(j, result)
        for cid, detail in (('v1:q03_stock', stage_verify._detail(result)), ('v2:q03_stock:values', sweep.detail())):
            res = Result('verify')
            res.add(cid, 'error', 'gold[2] q03_stock', **detail)
            self.assertEqual(res.checks[0].detail['parameter'], 'part_clas')
            self.assertTrue(stage_verify._next_action(res).endswith('params or param_sets, then rerun build, cube and verify'))
            self.assertIn('parameter=part_clas', console.brief(detail, 500))
        res = Result('expect')
        res.add('expect:q03_stock[0]', 'error', 'gold[2].expect[0]', **stage_verify._detail(result))
        self.assertTrue(expect.next_action(res).startswith('gold[2].expect[0]: its gold SQL uses the parameter :part_clas'))


if __name__ == '__main__':
    unittest.main()
