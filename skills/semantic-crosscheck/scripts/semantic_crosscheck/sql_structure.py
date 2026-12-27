"""Opt-in, offline PostgreSQL 17 syntax comparison against authored expectations.

This is a structural diagnostic, not a catalog/type checker or a semantic oracle.
The optional GPL pglast binding is installed separately, never vendored.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import sys

from . import semantic_preflight as guarded, stops
from .result import EXIT_CONFIG, EXIT_ENV, Result

STAGE = 'sql_structure'
SQL_LIMIT = 64 * 1024
AST_DEPTH = 24   # a cast of a bound of BETWEEN stands at depth 19
PGLAST_VERSION = 'v7.22'
AGGREGATES = {'sum', 'count', 'avg', 'min', 'max'}
OPERATORS = {'=', '<>', '<', '<=', '>', '>='}
_PARAMETER = re.compile(r'[^\W\d]\w*')
_TYPE = re.compile(r'[\w ."]{1,200}')


class _Unsupported(Exception):
    pass


class _Incomplete(Exception):
    pass


def _keys(value, required, optional=(), exception=guarded._Invalid):
    if not isinstance(value, dict) or set(value) - set(required) - set(optional):
        raise exception()
    if set(required) - set(value):
        raise exception()
    return value


def _identifier(value):
    if not isinstance(value, str) or not value or '\x00' in value or len(value.encode('utf-8')) > 63:
        raise guarded._Invalid()
    return value


def _operand(value):
    """(type, literal), or ("parameter", number or name, text of its cast or None)."""
    if isinstance(value, dict) and 'parameter' in value:
        _keys(value, {'parameter'}, {'cast'})
        which, cast = value['parameter'], value.get('cast')
        numbered = type(which) is int and 1 <= which <= 65535
        if not numbered and not _PARAMETER.fullmatch(_identifier(which)):
            raise guarded._Invalid()
        if 'cast' in value and (not isinstance(cast, str) or not _TYPE.fullmatch(cast)):
            raise guarded._Invalid()
        return ('parameter', which, cast)
    if not isinstance(value, dict) or len(value) != 1:
        raise guarded._Invalid()
    if 'literal' in value:
        scalar = value['literal']
        if type(scalar) is bool:
            return ('boolean', scalar)
        if type(scalar) is int and -(2 ** 31) <= scalar < 2 ** 31:
            return ('integer', scalar)
        if isinstance(scalar, str) and '\x00' not in scalar and len(scalar.encode('utf-8')) <= 4096:
            return ('string', scalar)
    raise guarded._Invalid()


def _expect(doc):
    # Reuse duplicate-key/depth/node/finite-number rules for callers of evaluate.
    doc = guarded._decode(json.dumps(doc, ensure_ascii=False).encode('utf-8'))
    required = {'version', 'relation', 'select', 'group_by', 'where'}
    if isinstance(doc, dict) and not set(doc) - required and required - set(doc):
        raise _Incomplete()
    _keys(doc, required)
    if type(doc['version']) is not int or doc['version'] != 1:
        raise guarded._Invalid()
    relation = _keys(doc['relation'], {'name'}, {'schema'})
    relation = (None if 'schema' not in relation else _identifier(relation['schema']),
                _identifier(relation['name']))
    if any(not isinstance(doc[key], list) for key in ('select', 'group_by', 'where')) or not doc['select']:
        raise guarded._Invalid()
    selected = []
    for item in doc['select']:
        _keys(item, {'column'}, {'aggregate', 'as'})
        column, name = _identifier(item['column']), _identifier(item['as']) if 'as' in item else None
        if 'aggregate' in item:
            if item['aggregate'] not in AGGREGATES or (column == '*' and item['aggregate'] != 'count'):
                raise guarded._Invalid()
            selected.append((('aggregate', item['aggregate'], column), name))
        else:
            if column == '*':
                raise guarded._Invalid()
            selected.append((('column', column), name))
    grouping = sorted(_identifier(item) for item in doc['group_by'])
    predicates = []
    for item in doc['where']:
        if not isinstance(item, dict):
            raise guarded._Invalid()
        operator = item.get('op')
        if operator == 'between':
            _keys(item, {'column', 'op', 'lower', 'upper'})
            predicates.append((_identifier(item['column']), operator, _operand(item['lower']), _operand(item['upper'])))
        else:
            _keys(item, {'column', 'op', 'value'})
            if operator not in OPERATORS:
                raise guarded._Invalid()
            predicates.append((_identifier(item['column']), operator, _operand(item['value'])))
    return relation, selected, grouping, predicates


def _node(value, tag, required=(), optional=()):
    _keys(value, {tag}, exception=_Unsupported)
    return _keys(value[tag], required, optional, exception=_Unsupported)


def _strings(values):
    if not isinstance(values, list):
        raise _Unsupported()
    return [_node(item, 'String', {'sval'})['sval'] for item in values]


def _column(value):
    node = _node(value, 'ColumnRef', {'fields'}, {'location'})
    fields = _strings(node['fields'])
    if len(fields) != 1:
        raise _Unsupported()
    return _identifier(fields[0])


def _numbered(scan, sql):
    """The statement with $1, $2 ... for its :name parameters, and their names. The scanner of PostgreSQL finds them: a
    colon in a string, a comment, a quoted name or a cast begins none."""
    names, parts, at, tokens = [], [], 0, scan(sql)
    for colon, word in zip(tokens, tokens[1:]):
        name = sql[word.start:word.end + 1]
        if colon.name != 'ASCII_58' or word.start != colon.end + 1 or not _PARAMETER.fullmatch(name):
            continue
        if name not in names:
            names.append(name)
        parts += [sql[at:colon.start], f'${names.index(name) + 1}']
        at = word.end + 1
    if names and any(token.name == 'PARAM' for token in tokens):
        raise _Unsupported()   # which value $1 gets beside :name depends on the driver
    return ''.join(parts) + sql[at:], names


def _type(value):
    """The name of a type as the parser writes it, without pg_catalog: PostgreSQL looks there first."""
    node = _keys(value, {'names', 'typemod'}, {'location'}, exception=_Unsupported)
    names = _strings(node['names'])
    if node['typemod'] != -1 or not names:
        raise _Unsupported()
    return tuple(names[1:] if names[0] == 'pg_catalog' and len(names) == 2 else names)


def _expected_types(parse, predicates):
    """The expected predicates with the parsed names of their casts, so that timestamptz and timestamp with time zone are
    one type."""
    def typed(value):
        if value[0] != 'parameter' or value[2] is None:
            return value
        doc = guarded._decode(parse(f'SELECT CAST(NULL AS {value[2]})').encode('utf-8'), AST_DEPTH)
        target, = doc['stmts'][0]['stmt']['SelectStmt']['targetList']
        cast = _node(_node(target, 'ResTarget', {'val'}, {'location'})['val'], 'TypeCast', {'arg', 'typeName'}, {'location'})
        return (*value[:2], _type(cast['typeName']))
    return sorted(((column, operator, *map(typed, values)) for column, operator, *values in predicates), key=repr)


def _ast_operand(value, names):
    cast = None
    if isinstance(value, dict) and 'TypeCast' in value:
        node = _node(value, 'TypeCast', {'arg', 'typeName'}, {'location'})
        value, cast = node['arg'], _type(node['typeName'])
        if not isinstance(value, dict) or 'ParamRef' not in value:
            raise _Unsupported()   # only a parameter can have a cast here
    if isinstance(value, dict) and 'ParamRef' in value:
        number = _node(value, 'ParamRef', {'number'}, {'location'})['number']
        return (*_operand({'parameter': names[number - 1] if names else number})[:2], cast)
    node = _node(value, 'A_Const', (), {'ival', 'sval', 'boolval', 'location'})
    fields = set(node) - {'location'}
    if fields == {'ival'}:
        scalar = _keys(node['ival'], (), {'ival'}, exception=_Unsupported).get('ival', 0)
    elif fields == {'sval'}:
        scalar = _keys(node['sval'], (), {'sval'}, exception=_Unsupported).get('sval', '')
    elif fields == {'boolval'}:
        scalar = _keys(node['boolval'], (), {'boolval'}, exception=_Unsupported).get('boolval', False)
    else:
        raise _Unsupported()
    return _operand({'literal': scalar})


def _selection(value):
    """(item, name of its column in the answer): without AS, PostgreSQL takes the name of the column or the function."""
    target = _node(value, 'ResTarget', {'val'}, {'name', 'location'})
    item = _selected(target['val'])
    return item, _identifier(target.get('name', item[1]))


def _selected(value):
    if isinstance(value, dict) and 'ColumnRef' in value:
        return ('column', _column(value))
    call = _node(value, 'FuncCall', {'funcname', 'funcformat'}, {'args', 'agg_star', 'location'})
    names = _strings(call['funcname'])
    if len(names) != 1 or names[0] not in AGGREGATES or call['funcformat'] != 'COERCE_EXPLICIT_CALL':
        raise _Unsupported()
    if call.get('agg_star') is True:
        if names[0] != 'count' or call.get('args'):
            raise _Unsupported()
        return ('aggregate', 'count', '*')
    args = call.get('args')
    if not isinstance(args, list) or len(args) != 1:
        raise _Unsupported()
    return ('aggregate', names[0], _column(args[0]))


def _predicates(value, params):
    if isinstance(value, dict) and 'BoolExpr' in value:
        node = _node(value, 'BoolExpr', {'boolop', 'args'}, {'location'})
        if node['boolop'] != 'AND_EXPR' or not isinstance(node['args'], list) or len(node['args']) < 2:
            raise _Unsupported()
        return [item for child in node['args'] for item in _predicates(child, params)]
    node = _node(value, 'A_Expr', {'kind', 'name', 'lexpr', 'rexpr'}, {'location'})
    column = _column(node['lexpr'])
    names = _strings(node['name'])
    if node['kind'] == 'AEXPR_BETWEEN' and names == ['BETWEEN']:
        bounds = _node(node['rexpr'], 'List', {'items'})['items']
        if not isinstance(bounds, list) or len(bounds) != 2:
            raise _Unsupported()
        return [(column, 'between', _ast_operand(bounds[0], params), _ast_operand(bounds[1], params))]
    if node['kind'] != 'AEXPR_OP' or len(names) != 1 or names[0] not in OPERATORS:
        raise _Unsupported()
    return [(column, names[0], _ast_operand(node['rexpr'], params))]


def _structure(doc, params):
    _keys(doc, {'version', 'stmts'}, exception=_Unsupported)
    if type(doc['version']) is not int or doc['version'] // 10000 != 17:
        raise _Unsupported()
    if not isinstance(doc['stmts'], list) or len(doc['stmts']) != 1:
        raise _Unsupported()
    raw = _keys(doc['stmts'][0], {'stmt'}, {'stmt_location', 'stmt_len'}, exception=_Unsupported)
    select = _node(raw['stmt'], 'SelectStmt', {'targetList', 'fromClause', 'limitOption', 'op'},
                   {'whereClause', 'groupClause'})
    if select['op'] != 'SETOP_NONE' or select['limitOption'] != 'LIMIT_OPTION_DEFAULT':
        raise _Unsupported()
    if not isinstance(select['fromClause'], list) or len(select['fromClause']) != 1:
        raise _Unsupported()
    relation = _node(select['fromClause'][0], 'RangeVar', {'relname', 'inh', 'relpersistence'},
                     {'schemaname', 'location'})
    if relation['inh'] is not True or relation['relpersistence'] != 'p':
        raise _Unsupported()
    relation = (None if 'schemaname' not in relation else _identifier(relation['schemaname']),
                _identifier(relation['relname']))
    if not isinstance(select['targetList'], list) or not select['targetList']:
        raise _Unsupported()
    selected = [_selection(item) for item in select['targetList']]
    grouping = sorted(_column(item) for item in select.get('groupClause', []))
    if any(name in grouping and item != ('column', name) for item, name in selected):
        raise _Unsupported()   # GROUP BY can mean this column of the answer or one of the table: only the catalog tells
    predicates = _predicates(select['whereClause'], params) if 'whereClause' in select else []
    return relation, selected, grouping, sorted(predicates, key=repr)


def _parser():
    """Import only when explicitly invoked; never install or contact a service."""
    try:
        import pglast
        from pglast import parser
        if pglast.__version__ != PGLAST_VERSION or parser.get_postgresql_version()[0] != 17:
            return None
        return parser.parse_sql_json
    except Exception:
        return None


INSTALL = ('The parser pglast is missing or has another version. Run this command, then rerun sql-structure: '
           '<python> -m pip install -r "<plugin>/requirements/sql-structure.txt"')
NEXT = {'parser_unavailable': INSTALL,
        'unsupported_or_invalid_sql': ('The first paragraph of docs/sql-structure.md lists what this stage does not read, for example WITH, '
                                       'JOIN and table aliases. Write the query without them, or check it with verify only.')}
CAST = ('Compare the casts of the parameters. Where a cast in the SQL is intended, write "cast": "<type>" beside that parameter '
        'in the expectation.')


def _result(status, reason):
    result = Result(STAGE)
    result.add('structure_admission', status, reason=reason)
    result.not_proven = ['Business meaning, SQL execution, catalog binding, types, parameter values and data correctness.']
    result.next_safe_action = NEXT.get(reason, 'Correct the expectation: docs/sql-structure.md lists its entries.')
    return result


def evaluate(sql, expected):
    """Compare admitted syntax only; no authored identifiers or values escape."""
    try:
        if not isinstance(sql, str) or '\x00' in sql or not sql.strip() or len(sql.encode('utf-8')) > SQL_LIMIT:
            raise guarded._Invalid()
        wanted = _expect(expected)
    except _Incomplete:
        return _result('not_run', 'needs_clarification')
    except Exception:
        return _result('error', 'invalid_expectation_or_sql')
    parse = _parser()
    if parse is None:
        return _result('not_run', 'parser_unavailable')
    try:
        wanted = (*wanted[:3], _expected_types(parse, wanted[3]))
    except Exception:
        return _result('error', 'invalid_expectation_or_sql')
    try:
        from pglast.parser import scan   # _parser() has loaded it
        text, params = _numbered(scan, sql)
        actual = _structure(guarded._decode(parse(text).encode('utf-8'), AST_DEPTH), params)
    except Exception:
        return _result('not_run', 'unsupported_or_invalid_sql')
    return _compared(actual, wanted)


def _compared(actual, wanted):
    relation, selected, grouping, predicates = actual
    columns = list(zip(selected, wanted[1]))
    matches = {'relation': relation == wanted[0],
               'selection': len(selected) == len(wanted[1]) and all(
                   item == expected and name in (None, own) for (item, own), (expected, name) in columns),
               'grouping': grouping == wanted[2], 'predicates': predicates == wanted[3]}
    casts_differ = not matches['predicates'] and _without_casts(predicates) == _without_casts(wanted[3])
    result = Result(STAGE)
    for check_id, same in matches.items():
        result.add(check_id, 'pass' if same else 'fail', reason='structure_matches' if same else
                   'cast_mismatch' if check_id == 'predicates' and casts_differ else 'structure_mismatch')
    result.not_proven = ['Business meaning, SQL execution, catalog binding, aggregate resolution, types, parameter values and data correctness.']
    unnamed = [str(n) for n, ((item, own), (_, name)) in enumerate(columns, 1) if name is None and own != item[1]]
    if unnamed:
        result.not_proven.append('The names of these columns of the answer were not compared, because the expectation gives them no "as": '
                                 + ', '.join(unnamed) + '.')
    result.next_safe_action = (CAST if casts_differ else
                               'Review mismatches locally; independently verify business meaning and runtime behavior.')
    return result


def _without_casts(predicates):
    return sorted(((column, operator, *(value[:2] for value in values)) for column, operator, *values in predicates), key=repr)


def _options():
    parser = guarded._Parser(prog='sxc.py sql-structure', allow_abbrev=False,
                     description='Compare PostgreSQL 17 syntax with explicit structural expectations offline.')
    for name in ('sql', 'expect'):
        parser.add_argument('--' + name, action='append', required=True, metavar='FILE')
    parser.add_argument('--out', action='append', metavar='DIR')
    parser.add_argument('--quiet', action='count', default=0)
    return parser


def _arguments(argv):
    if not argv or argv[0] != 'sql-structure':
        raise guarded._Invalid()
    args = _options().parse_args(argv[1:])
    for name in ('sql', 'expect', 'out'):
        values = getattr(args, name)
        if values is not None:
            if len(values) != 1 or not values[0] or '\x00' in values[0]:
                raise guarded._Invalid()
            setattr(args, name, values[0])
    if args.quiet > 1:
        raise guarded._Invalid()
    return args


def _protect(inputs, out):
    """Use the same guarded capture and output policy without changing its stage."""
    directory = out / STAGE
    guarded._inspect(out, directory=True, missing=True)
    guarded._inspect(directory, directory=True, missing=True)
    targets = [out / '.gitignore', directory / 'result.json', directory / 'result.json.part']
    for target in targets:
        guarded._inspect(target, missing=True)
    for source in inputs:
        source.unchanged()
        if any(guarded._aliases(source.path, target) for target in [out, directory, *targets]):
            raise guarded._Invalid()
        if source.path.resolve() in out.resolve().parents:
            raise guarded._Invalid()


def _publish(result, inputs, out):
    _protect(inputs, out)
    created = not out.exists()
    out.mkdir(parents=True, exist_ok=True)
    _protect(inputs, out)
    if created:
        fd = os.open(out / '.gitignore', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as stream:
            stream.write('*\n')
    _protect(inputs, out)
    published = guarded._Captured.read(result.write(out))
    own_bytes = json.dumps(result.to_dict(), ensure_ascii=False, indent=1).encode('utf-8')
    if published.raw != own_bytes:
        # A different writer's bytes are never ours to clean up.
        raise guarded._Invalid()
    try:
        _protect(inputs, out)
        published.unchanged()
    except Exception:
        try:
            published.unchanged()
            published.path.unlink()
        except Exception:
            pass
        raise


def _candidate_out(argv):
    from .result import argv_option
    explicit = argv_option(argv, ('--out',))
    if explicit:
        return Path(explicit)
    sql_arg = argv_option(argv, ('--sql',))
    return Path(sql_arg).parent / '.sxc' if sql_arg else None


def cli(argv, _parser_factory, summary):
    from .result import discard_own_verdict
    cleared_prior = False
    try:
        args = _arguments(argv)
    except SystemExit as exc:
        if exc.code:
            discard_own_verdict(_candidate_out(argv), STAGE, protected_paths=argv)
        return exc.code
    except Exception as refusal:
        discard_own_verdict(_candidate_out(argv), STAGE, protected_paths=argv)
        stop = stops.refused('sql-structure', str(refusal), _options(), argv, takes_config=False)
        sys.stderr.write(stops.console(STAGE, 'invalid_arguments', stop, quiet='--quiet' in argv))
        return EXIT_CONFIG
    try:
        inputs = [guarded._Captured.read(getattr(args, name)) for name in ('sql', 'expect')]
        out = Path(args.out).absolute() if args.out else inputs[0].path.parent / '.sxc'
        _protect(inputs, out)
        (out / STAGE / 'result.json').unlink(missing_ok=True)
        cleared_prior = True
        try:
            result = evaluate(inputs[0].raw.decode('utf-8-sig'), guarded._decode(inputs[1].raw))
        except Exception:
            result = _result('error', 'invalid_expectation_or_sql')
        result.inputs = {name + '_sha256': hashlib.sha256(source.raw).hexdigest()
                         for name, source in zip(('sql', 'expectation'), inputs)}
        result.inputs['generator_sha256'] = hashlib.sha256(
            Path(__file__).read_bytes() + Path(guarded.__file__).read_bytes()).hexdigest()
        result.provenance = {'schema_version': 1, 'binding': 'not_applicable'}
        result.runtime_evidence = {'schema_version': 1, 'binding': 'not_applicable'}
        result._suppress_paths = True
        _publish(result, inputs, out)
    except Exception as cause:
        if not cleared_prior:
            cand = Path(args.out) if getattr(args, 'out', None) else _candidate_out(argv)
            discard_own_verdict(cand, STAGE, protected_paths=argv)
        stop = stops.stopped('sql-structure', args, cause, _options(), takes_config=False)
        sys.stderr.write(stops.console(STAGE, 'invalid_input', stop, quiet=bool(args.quiet)))
        return EXIT_CONFIG
    print(summary(result, out / STAGE / 'result.json', bool(args.quiet)))
    if any(check.detail.get('reason') == 'parser_unavailable' for check in result.checks):
        return EXIT_ENV
    return EXIT_CONFIG if result.status == 'error' else result.exit_code()
