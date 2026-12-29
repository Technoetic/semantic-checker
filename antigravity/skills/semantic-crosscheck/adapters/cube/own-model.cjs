'use strict';
// semantic-crosscheck: an existing Cube model for the stage check-model (stage_check_model.py). Two modes:
//
//   node own-model.cjs facts <cube home>   compiles ./model without a database or a server and writes ./facts.json:
//                                          members, primary keys and joins as SQL, or Cube's compile error
//   node own-model.cjs serve <cube home>   starts the installed server.js for ./model
//
// <cube home> is the folder of the installed adapter (node_modules, server.js). This file is not part of it: it is not
// in ADAPTER_FILES of cube_run.py, so an installation made by an earlier version stays valid.
// Two features of the model are switched off in both modes, and the stage says so: pre-aggregations (every query must
// run on the source tables, and no Cube Store is there) and access policies (no user is signed in).
const fs = require('fs');
const path = require('path');
const { createRequire } = require('module');

const [mode, homeArgument] = process.argv.slice(2);
const home = path.resolve(homeArgument);
const installed = createRequire(path.join(home, 'package.json'));
const SOURCE = '@cubejs-backend/schema-compiler/dist/src/compiler/CubeEvaluator';

const { CubeEvaluator } = installed(SOURCE);
const evaluator = CubeEvaluator.prototype;
for (const name of ['preAggregationsForCube', 'preAggregationsForCubeAsArray', 'preAggregations',
  'isRbacEnabled', 'isRbacEnabledForCube']) {
  if (typeof evaluator[name] !== 'function') {
    fs.writeSync(2, `SXC_ERROR this Cube version has no CubeEvaluator.${name}\n`);
    process.exit(1);
  }
}
evaluator.preAggregationsForCube = () => ({});
evaluator.preAggregationsForCubeAsArray = () => [];
evaluator.preAggregations = () => [];
evaluator.isRbacEnabled = () => false;
evaluator.isRbacEnabledForCube = () => false;

const RELATIONSHIPS = { hasMany: 'one_to_many', hasOne: 'one_to_one', belongsTo: 'many_to_one' };

// SQL that stands alone. A text that needs a value (from a filter or a signed-in user) cannot be used in a check.
const plain = (query, sql) => {
  const [text, params] = query.paramAllocator.buildSqlAndParams(sql);
  if (params.length) throw new Error('its SQL needs a value that only a query can give');
  return text;
};

const attempt = (build) => {
  try {
    return build();
  } catch (e) {
    return { error: String((e && e.message) || e).split(/\r?\n/, 1)[0].slice(0, 300) };
  }
};

const isPublic = (member) => member.public !== false && member.isVisible !== false;

async function facts() {
  const { prepareCompiler, createQuery } = installed('@cubejs-backend/schema-compiler');
  const { FileRepository } = installed('@cubejs-backend/shared');
  const compilers = prepareCompiler(new FileRepository('model'),
    // as the server compiles it: require() of Node's modules is allowed, COMPILE_CONTEXT is not
    { adapter: 'postgres', standalone: true, allowNodeRequire: true });
  await compilers.compile();
  const { cubeEvaluator, joinGraph, metaTransformer } = compilers;
  const newQuery = (options) => createQuery(compilers, 'postgres', { timezone: 'UTC', ...options });
  const sqlOf = (options) => attempt(() => {
    const [sql] = newQuery({ measures: [], dimensions: [], ...options }).buildSqlAndParams();
    return { sql };
  });

  // A query on one member. Some measures (time shifts for example) can only be built together with a date, so a
  // second query adds the first time dimension of the same cube.
  const measureSql = (measure, times) => {
    const alone = sqlOf({ measures: [measure] });
    if (!alone.error || !times.length) return alone;
    const dated = sqlOf({
      measures: [measure],
      timeDimensions: [{ dimension: times[0], granularity: 'day', dateRange: ['2026-01-01', '2026-01-31'] }],
    });
    return dated.error ? alone : dated;
  };

  // The joins that a member of a view brings into a query. The view's join_path decides them, not the shortest way, except
  // for those that the SQL of the member brings by itself (sql_joins).
  const joinsOf = (kind, name) => {
    const found = attempt(() => (newQuery({ measures: [], dimensions: [], [`${kind}s`]: [name] }).join || {}).joins || []);
    return found.error ? [] : found.map((join) => `${join.originalFrom}.${join.originalTo}`);
  };

  // The rows of one cube and its primary key, as one side of a check.
  const side = (query, cube) => ({
    table: plain(query, query.cubeSql(cube)),
    alias: query.cubeAlias(cube),
    keys: (cubeEvaluator.primaryKeys[cube] || []).map((key) => plain(query, query.primaryKeySql(key, cube))),
  });

  const members = [];
  const cubes = [];
  for (const { config } of metaTransformer.cubes) {
    const definition = cubeEvaluator.cubeFromPath(config.name);
    const view = Boolean(definition.isView);
    const keys = view ? [] : cubeEvaluator.primaryKeys[config.name] || [];
    const edges = Object.values(joinGraph.edges).filter((edge) => edge.from === config.name).length;
    cubes.push({
      name: config.name,
      file: String(definition.fileName || '').replace(/\\/g, '/'),
      view,
      data_source: definition.dataSource || 'default',
      pre_aggregations: Object.keys(definition.preAggregations || {}).length,
      key_names: keys,
      joins_left_out: (definition.joins || []).length - edges,
      rows: view ? null : attempt(() => side(newQuery({}), config.name)),
    });
    const visible = { dimension: config.dimensions, measure: config.measures, segment: config.segments };
    const times = config.dimensions.filter((d) => d.type === 'time').map((d) => d.name);
    const anchor = keys.length ? [`${config.name}.${keys[0]}`] : config.dimensions.slice(0, 1).map((d) => d.name);
    for (const [kind, list] of Object.entries(visible)) {
      for (const member of list || []) {
        if (!isPublic(config) || !isPublic(member)) {
          members.push({ name: member.name, kind, public: false });
          continue;
        }
        // A time dimension is asked for twice, as it is and as a period, because Cube adds casts to the second. The first
        // alone tells whether only these casts fail.
        const period = member.type === 'time' ? [{ dimension: member.name, granularity: 'month' }] : [];
        const source = { dimension: () => sqlOf({ dimensions: [member.name], timeDimensions: period }),
          measure: () => measureSql(member.name, times),
          segment: () => sqlOf({ segments: [member.name], dimensions: anchor }) }[kind]();
        const short = member.name.slice(config.name.length + 1);
        const alias = member.aliasMember || ((definition[`${kind}s`] || {})[short] || {}).aliasMember;
        members.push({ name: member.name, kind, public: true, type: member.type || null,
          agg: member.aggType || null, alias: alias || null, ...source,
          ...(view ? { joins: joinsOf(kind, member.name), sql_joins: alias ? joinsOf(kind, alias) : [] } : {}),
          ...(period.length ? { plain_sql: sqlOf({ dimensions: [member.name] }).sql } : {}) });
      }
    }
  }

  const joins = Object.values(joinGraph.edges).map(({ from, to, join }) => ({
    from,
    to,
    relationship: RELATIONSHIPS[join.relationship] || join.relationship,
    ...attempt(() => {
      const query = newQuery({});
      return { on: plain(query, query.evaluateSql(from, join.sql)), left: side(query, from), right: side(query, to) };
    }),
  }));
  return { cubes, members, joins };
}

const write = (value) => fs.writeFileSync('facts.json', JSON.stringify(value));

if (mode === 'serve') {
  installed('./server.js');
} else if (mode === 'facts') {
  for (const name of ['log', 'info', 'warn', 'error', 'debug', 'trace']) {
    console[name] = () => {};
  }
  facts().then((value) => { write(value); process.exit(0); })
    .catch((e) => { write({ compile_error: String((e && e.message) || e) }); process.exit(0); });
} else {
  fs.writeSync(2, 'SXC_ERROR usage: own-model.cjs facts|serve <cube home>\n');
  process.exit(2);
}
