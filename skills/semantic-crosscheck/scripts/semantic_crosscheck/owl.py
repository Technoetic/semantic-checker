"""OWL ontology of one hierarchy, reasoned with HermiT, and the SQL definitions it is compared with (V5).

Why: the closure table and the membership questions an analyst asks ("which items contain a raw material?") are
answered by SQL; an OWL ontology answers the same questions from axioms. Building the ontology from the same rows and
checking HermiT's answers against SQL catches a closure or a definition that is wrong in one of the layers, and
HermiT's consistency check catches rows that contradict the model (an item of a no_children class with a child).

The ontology (design section 7), in a fresh in-memory owlready2 World per run:
  - a class named after the node entity (its IRI is naming.rdf_entity_class of the node entity) and one subclass per
    ontology.classes value, pairwise disjoint
  - the edge property naming.owl_edge_property(h), domain and range the node class, a sub-property of the transitive
    naming.owl_closure_property(h)
  - one individual per node key and per edge endpoint, with generated names in a namespace of their own (row values
    never become IRIs); endpoints missing from the node table are plain Things
  - `C SubClassOf not (<h> some Thing)` for every ontology.no_children value
  - every ontology.defined class equivalent to the expression of its kind (definition())
HermiT runs through owlready2's sync_reasoner_hermit(world, infer_property_values=True) while tempfile.tempdir points
at a private directory that is removed afterwards (owlready2 leaves its input file behind when the ontology is
inconsistent). The Pellet reasoner bundled with owlready2 is never called.

HermiT ends normally, with exit code 0 and no inference, when it cannot use the address of its input file; "no error"
is therefore no answer. hermit() gives it a percent-encoded address (_InputAddress) and puts a few axioms of its own
into the file (_Canary): a run without the two inferences they entail raises OntologyNotRead. They are gone from the
world before hermit() returns, so no count, answer or export holds them.

Answers: the OWL closure is the inferred <h>_plus values united with the asserted <h> edges (the inferred values omit
pairs already asserted through the sub-property). Defined-class members are compared on node-table individuals only,
like their SQL definitions (defined_sql): the range axiom makes an endpoint missing from the node table a node too, so
such members are counted apart instead of compared. Keys are compared in canonical form (canon).
owlready2 is imported lazily: only the reason stage needs it.
"""

import contextlib
import os
import secrets
import shutil
import subprocess
import tempfile
import time
import types
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

from . import canon, db, ident, naming, procutil
from .result import EXIT_CONFIG, StageError

CLASS_KINDS = ("contains_class", "class_with_child", "class_used_as_part")
EDGE_ATTR, CLOSURE_ATTR = "sxc_edge", "sxc_closure"   # Python attribute names of the two properties, never IRIs
INDIVIDUALS = "node/"                                # individuals live under <iri>node/, apart from classes
SNAPSHOT_SQL = "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"


class TooManyIndividuals(Exception):
    """The node keys and edge endpoints exceed verify.owl_max_individuals: no ontology is built."""

    def __init__(self, individuals: int, limit: int):
        super().__init__(f"{individuals} individuals exceed verify.owl_max_individuals = {limit}")
        self.individuals, self.limit = individuals, limit


class ReasonerError(Exception):
    """HermiT gave no answer (Java missing or failing). The message is the exception type only: Java's output is not
    kept. reason is the code the check carries, detail() all it says."""
    reason = "reasoner_error"

    def detail(self) -> dict:
        return {"reason": self.reason, **({"exception": str(self)} if str(self) else {})}


class OntologyNotRead(ReasonerError):
    """HermiT ended normally but without the inferences of _Canary: it did not read the file with the ontology."""
    reason = "ontology_not_read"


class AxiomMissing(ReasonerError):
    """The generated ontology lacks a rule of the configuration, so HermiT was not asked. The message names the entries."""
    reason = "expected_check_missing"

    def detail(self) -> dict:
        return {"reason": self.reason, "missing": str(self)}


@dataclass(frozen=True)
class ClassCounts:
    """What the same rows say about the class values, counted in SQL: an answer that needs neither the ontology nor
    HermiT. An item is one node key, however many rows it has."""
    items: int
    without_class: int               # items with none of the ontology.classes values
    two_classes: int                 # items with more than one of them, which are disjoint classes
    no_children_in_hierarchy: int    # items of an ontology.no_children class that are a parent or a child
    no_children_with_children: int   # those that are a parent
    by_class: dict                   # ontology.classes value -> items that have it

    def contradicted(self) -> bool:
        """The rows contradict the ontology: its axioms leave no other way to do so."""
        return bool(self.no_children_with_children or self.two_classes)


@dataclass
class Graph:
    """The rows an ontology is built from."""
    nodes: dict          # node key (raw value) -> set of class column values (as text)
    edges: list          # distinct (parent, child) pairs, both non-NULL
    counts: ClassCounts | None = None   # filled by read() when ontology.classes has entries

    def outside(self) -> list:
        """Edge endpoints that are not node keys, in first-seen order."""
        found = {}
        for pair in self.edges:
            for k in pair:
                if k not in self.nodes:
                    found.setdefault(k, None)
        return list(found)


@dataclass
class Reasoned:
    """HermiT's answers; closure and members are filled only when the ontology is consistent."""
    consistent: bool
    individuals: int
    node_rows: int                 # individuals of node-table keys
    outside_node_table: int        # individuals of edge endpoints missing from the node table
    edges: int
    hermit_ms: int
    closure: set = field(default_factory=set)       # canonical (ancestor, descendant) pairs
    members: dict = field(default_factory=dict)     # defined class name -> canonical node keys
    outside: dict = field(default_factory=dict)     # defined class name -> members outside the node table


@dataclass
class _Model:
    world: object
    closure: object                # the transitive super-property
    defined: dict                  # defined class name -> owlready2 class
    keys: dict                     # individual IRI -> raw key
    node_iris: set                 # IRIs of the node-table individuals


@dataclass(frozen=True)
class AxiomGroup:
    """One removable logical unit; source values stay in the graph, never in this descriptor.

    Declarations (Thing classes, ObjectProperties and individual names) are fixed background. The disjointness
    block and each defined-class equivalence are single groups, rather than purported individual RDF triples.
    """
    id: str
    kind: str
    config_ref: str
    token: tuple = field(repr=False)


class AxiomGroupLimit(Exception):
    """Bounded diagnostic collection stopped before constructing an oversized descriptor list."""


def _key_order(key):
    return type(key).__name__, canon.key(key)


def _ordered_graph(graph: Graph) -> Graph:
    return Graph(dict(sorted(graph.nodes.items(), key=lambda pair: _key_order(pair[0]))),
                 sorted(graph.edges, key=lambda pair: (_key_order(pair[0]), _key_order(pair[1]))))


def axiom_groups(cfg, graph: Graph, *, max_groups: int | None = None,
                 deadline: float | None = None, _ordered: bool = False) -> list[AxiomGroup]:
    """Stable ordinal ids for the generated axioms, independent of dictionary/edge row order.

    The ids are local to this snapshot; they are deliberately not hashes of private keys. Class-map references are
    to the map as a whole so its raw class-column values never become part of the public diagnostic.
    """
    def checkpoint():
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError()
    checkpoint()
    o = cfg.ontology
    if not _ordered:
        graph = _ordered_graph(graph)
    checkpoint()
    href = f"hierarchies.{o.hierarchy}"
    groups = []
    def add(kind, ref, *positions):
        checkpoint()
        if max_groups is not None and len(groups) >= max_groups:
            raise AxiomGroupLimit()
        groups.append(AxiomGroup(f"a{len(groups) + 1:06d}", kind, ref, (kind, *positions)))
    for j, _value in enumerate(o.classes):
        add("class_subclass", "ontology.classes", j)
    if len(o.classes) > 1:
        add("disjoint_classes", "ontology.classes")
    add("closure_transitive", href)
    add("edge_subproperty", href)
    add("edge_domain", href)
    add("edge_range", href)
    for j, _value in enumerate(o.no_children):
        add("no_children", f"ontology.no_children[{j}]", j)
    for j, _defined in enumerate(o.defined):
        add("defined_equivalence", f"ontology.defined[{j}]", j)
    for j, (_key, values) in enumerate(graph.nodes.items()):
        known = []
        for i, value in enumerate(o.classes):
            checkpoint()
            if value in values:
                known.append(i)
        for i in known or [-1]:
            add("node_type", "ontology.class_column" if i >= 0 else href, j, i)
    for j, _pair in enumerate(graph.edges):
        add("edge_assertion", href, j)
    return groups


# ---- configuration --------------------------------------------------------------------------------------
def java_executable(env=None, which=procutil.which) -> str | None:
    """The java executable for HermiT: SXC_JAVA (an absolute file, or a command name looked up on PATH) when it is
    set, else java on PATH. Lookups never search the current directory (procutil.which)."""
    env = os.environ if env is None else env
    configured = env.get("SXC_JAVA")
    if configured:
        return configured if os.path.isabs(configured) and os.path.isfile(configured) else which(configured)
    return which("java")


def check_config(cfg) -> None:
    """Configuration errors config.load cannot see (exit 2): one OWL name used twice, classes without a class column."""
    o = cfg.ontology
    h = cfg.hierarchy(o.hierarchy, "ontology.hierarchy")
    names = [h.node, naming.owl_edge_property(h.name), naming.owl_closure_property(h.name), *o.classes.values(),
             *(d.name for d in o.defined)]
    for name in names:
        if names.count(name) > 1:
            raise StageError(f"crosscheck.toml [ontology]: the OWL name {name!r} is used twice (the node entity, the "
                             "hierarchy properties, ontology.classes and ontology.defined share one namespace)", EXIT_CONFIG)
    if o.classes and not o.class_column:
        raise StageError("crosscheck.toml [ontology.class_column]: ontology.classes needs the node-table column that "
                         "holds the class value", EXIT_CONFIG)


# ---- SQL --------------------------------------------------------------------------------------------------
def _hierarchy(cfg):
    h = cfg.hierarchies[cfg.ontology.hierarchy]
    return h, cfg.entities[h.node], cfg.entities[h.edge]


def _edges_where(h) -> str:
    return f"e.{ident.quote(h.parent)} IS NOT NULL AND e.{ident.quote(h.child)} IS NOT NULL"


def individuals_sql(cfg) -> str:
    """Count of the individuals: distinct node keys and edge endpoints."""
    h, node, edge = _hierarchy(cfg)
    k = ident.quote(node.key[0])
    edges = f"FROM {ident.qualified(edge.table)} e WHERE {_edges_where(h)}"
    return (f"SELECT count(*) FROM (SELECT n.{k} FROM {ident.qualified(node.table)} n WHERE n.{k} IS NOT NULL\n"
            f"  UNION SELECT e.{ident.quote(h.parent)} {edges}\n"
            f"  UNION SELECT e.{ident.quote(h.child)} {edges}) ids")


def nodes_sql(cfg) -> str:
    """Node keys with the class value as text (the SQL definitions compare the same text)."""
    _h, node, _edge = _hierarchy(cfg)
    k = ident.quote(node.key[0])
    cc = cfg.ontology.class_column
    cls = f"CAST(n.{ident.quote(cc)} AS text)" if cc else "CAST(NULL AS text)"
    return f"SELECT n.{k}, {cls} FROM {ident.qualified(node.table)} n WHERE n.{k} IS NOT NULL ORDER BY 1"


def edges_sql(cfg) -> str:
    h, _node, edge = _hierarchy(cfg)
    p, c = ident.quote(h.parent), ident.quote(h.child)
    return f"SELECT DISTINCT e.{p}, e.{c} FROM {ident.qualified(edge.table)} e WHERE {_edges_where(h)} ORDER BY 1, 2"


def closure_pairs_sql(cfg) -> str:
    h, _node, _edge = _hierarchy(cfg)
    return f"SELECT ancestor, descendant FROM {ident.qualified(naming.closure_table(cfg, h.name))}"


def defined_sql(cfg, defined) -> tuple[str, dict]:
    """(SELECT, parameters) of the SQL definition of a defined class (design section 7, node-table rows only):
      has_child           parents of at least one edge
      has_parent          children of at least one edge
      contains_class      ancestors in the closure table of a node of class C
      class_with_child    parents of class C
      class_used_as_part  children of class C
    Edges with a NULL end are no edges (as in the closure); the class value is compared as text, bound as :cls."""
    h, node, edge = _hierarchy(cfg)
    k, p, c = ident.quote(node.key[0]), ident.quote(h.parent), ident.quote(h.child)
    nodes, edges = ident.qualified(node.table), ident.qualified(edge.table)
    has_child = f"EXISTS (SELECT 1 FROM {edges} e WHERE e.{p} = n.{k} AND e.{c} IS NOT NULL)"
    has_parent = f"EXISTS (SELECT 1 FROM {edges} e WHERE e.{c} = n.{k} AND e.{p} IS NOT NULL)"
    params = {"cls": defined.cls} if defined.kind in CLASS_KINDS else {}

    def of_class(alias: str) -> str:
        return f"CAST({alias}.{ident.quote(cfg.ontology.class_column)} AS text) = :cls"

    if defined.kind == "has_child":
        where = has_child
    elif defined.kind == "has_parent":
        where = has_parent
    elif defined.kind == "contains_class":
        closure = ident.qualified(naming.closure_table(cfg, h.name))
        where = (f"EXISTS (SELECT 1 FROM {closure} x JOIN {nodes} m ON m.{k} = x.descendant "
                 f"WHERE x.ancestor = n.{k} AND {of_class('m')})")
    elif defined.kind == "class_with_child":
        where = f"{of_class('n')} AND {has_child}"
    elif defined.kind == "class_used_as_part":
        where = f"{of_class('n')} AND {has_parent}"
    else:
        raise ValueError(f"unknown defined kind {defined.kind!r}")
    return f"SELECT DISTINCT n.{k} FROM {nodes} n WHERE n.{k} IS NOT NULL AND {where}", params


def class_counts_sql(cfg) -> tuple[str, dict]:
    """(SELECT, parameters) of ClassCounts, one row with a column per field and then one per ontology.classes value.
    Edges with a NULL end are no edges; the class values are compared as text and bound, as in defined_sql."""
    h, node, edge = _hierarchy(cfg)
    o = cfg.ontology
    k, cc = ident.quote(node.key[0]), ident.quote(o.class_column)
    has = {value: f"i.c{j}" for j, value in enumerate(o.classes)}
    flags = "".join(f",\n    coalesce(bool_or(CAST(n.{cc} AS text) = :c{j}), false) AS c{j}" for j in range(len(has)))
    leaf = " OR ".join(has[value] for value in o.no_children) or "false"
    edges = f"FROM {ident.qualified(edge.table)} e WHERE {_edges_where(h)}"
    return (f"WITH i AS (SELECT n.{k} AS k{flags}\n"
            f"  FROM {ident.qualified(node.table)} n WHERE n.{k} IS NOT NULL GROUP BY n.{k}),\n"
            f"p AS (SELECT DISTINCT e.{ident.quote(h.parent)} AS k {edges}),\n"
            f"c AS (SELECT DISTINCT e.{ident.quote(h.child)} AS k {edges})\n"
            f"SELECT count(*),\n"
            f"  count(*) FILTER (WHERE NOT ({' OR '.join(has.values())})),\n"
            f"  count(*) FILTER (WHERE {' + '.join(f'CAST({x} AS integer)' for x in has.values())} > 1),\n"
            f"  count(*) FILTER (WHERE ({leaf}) AND (p.k IS NOT NULL OR c.k IS NOT NULL)),\n"
            f"  count(*) FILTER (WHERE ({leaf}) AND p.k IS NOT NULL)"
            + "".join(f",\n  count(*) FILTER (WHERE {x})" for x in has.values())
            + "\nFROM i LEFT JOIN p ON p.k = i.k LEFT JOIN c ON c.k = i.k"), {f"c{j}": v for j, v in enumerate(has)}


def class_counts(conn, cfg) -> ClassCounts:
    """ClassCounts of the configured class values (in the caller's transaction)."""
    sql, params = class_counts_sql(cfg)
    row = [int(n) for n in conn.run(sql, **params)[0]]
    return ClassCounts(*row[:5], by_class=dict(zip(cfg.ontology.classes, row[5:])))


def sql_defined_members(conn, cfg, defined) -> set:
    """Canonical node keys satisfying the SQL definition of a defined class (in the caller's transaction)."""
    sql, params = defined_sql(cfg, defined)
    return {canon.key(r[0]) for r in conn.run(sql, **params) or []}


def sql_closure_pairs(conn, cfg) -> set:
    """Canonical (ancestor, descendant) pairs of the closure table built by build."""
    return {(canon.key(a), canon.key(d)) for a, d in conn.run(closure_pairs_sql(cfg)) or []}


def closure_table_exists(conn, cfg) -> bool:
    h, _node, _edge = _hierarchy(cfg)
    return bool(db.scalar(conn, "SELECT to_regclass(:t) IS NOT NULL", t=naming.closure_table(cfg, h.name)))


def load_graph(conn, cfg) -> Graph:
    """Node keys with their class values and the distinct edges, in the caller's transaction. The individuals are
    counted first: TooManyIndividuals above verify.owl_max_individuals, before any row is read."""
    n = int(db.scalar(conn, individuals_sql(cfg)))
    if n > cfg.verify.owl_max_individuals:
        raise TooManyIndividuals(n, cfg.verify.owl_max_individuals)
    nodes: dict = {}
    for key, value in conn.run(nodes_sql(cfg)) or []:
        values = nodes.setdefault(key, set())
        if value is not None:
            values.add(value)
    return Graph(nodes, [(p, c) for p, c in conn.run(edges_sql(cfg)) or []])


def read(conn, cfg, closure_ready: bool) -> tuple[Graph, set | None, dict]:
    """Everything V5 compares, from one READ ONLY snapshot (REPEATABLE READ): the graph (TooManyIndividuals first)
    with its class counts, the closure table's pairs when closure_ready, and the SQL members of every defined class
    that can be evaluated (contains_class reads the closure table, so it also needs closure_ready)."""
    with db.read_only(conn, cfg.source.statement_timeout_ms):
        conn.run(SNAPSHOT_SQL)
        graph = load_graph(conn, cfg)
        if cfg.ontology.classes:
            graph.counts = class_counts(conn, cfg)
        pairs = sql_closure_pairs(conn, cfg) if closure_ready else None
        members = {d.name: sql_defined_members(conn, cfg, d) for d in cfg.ontology.defined
                   if closure_ready or d.kind != "contains_class"}
    return graph, pairs, members


# ---- ontology ----------------------------------------------------------------------------------------------
def definition(kind: str, node_cls, cls, edge, closure):
    """The class expression a defined class is equivalent to (design section 7)."""
    from owlready2 import Inverse, Thing
    if kind == "has_child":
        return node_cls & edge.some(Thing)
    if kind == "has_parent":
        return node_cls & Inverse(edge).some(Thing)
    if kind == "contains_class":
        return node_cls & closure.some(cls)
    if kind == "class_with_child":
        return cls & edge.some(Thing)
    if kind == "class_used_as_part":
        return cls & Inverse(edge).some(Thing)
    raise ValueError(f"unknown defined kind {kind!r}")


def build(cfg, graph: Graph, *, active_axioms: set[str] | None = None, _axiom_ordered: bool = False) -> _Model:
    """The ontology of the module docstring in a fresh owlready2 World.

    Optional active_axioms is private diagnostic support: fixed declarations plus just the selected removable
    groups. Omitting it preserves the normal ontology and its original construction path. The private worker's
    _axiom_ordered flag preserves parent-sorted row positions after replacing raw keys with opaque ordinals.
    """
    import owlready2
    from owlready2 import AllDisjoint, Not, ObjectProperty, Thing, TransitiveProperty
    o = cfg.ontology
    h = cfg.hierarchies[o.hierarchy]
    if active_axioms is not None:
        if not _axiom_ordered:
            graph = _ordered_graph(graph)
        groups = axiom_groups(cfg, graph, _ordered=True)
        by_token = {group.token: group.id for group in groups}
        if not set(active_axioms).issubset(group.id for group in groups):
            raise ValueError("unknown axiom group")
    def enabled(kind, *positions):
        return active_axioms is None or by_token[(kind, *positions)] in active_axioms
    base = o.iri or naming.DEFAULT_IRI
    world = owlready2.World()
    onto = world.get_ontology(base)
    individuals = onto.get_namespace(base + INDIVIDUALS)
    with onto:
        node_cls = types.new_class(h.node, (Thing,))
        classes = {value: types.new_class(name, (node_cls if enabled("class_subclass", j) else Thing,))
                   for j, (value, name) in enumerate(o.classes.items())}
        if len(classes) > 1 and enabled("disjoint_classes"):
            AllDisjoint(list(classes.values()))
        closure = types.new_class(naming.owl_closure_property(h.name),
                                  (ObjectProperty, TransitiveProperty) if enabled("closure_transitive") else (ObjectProperty,),
                                  exec_body=lambda body: body.update(python_name=CLOSURE_ATTR))
        edge = types.new_class(naming.owl_edge_property(h.name), (closure if enabled("edge_subproperty") else ObjectProperty,),
                               exec_body=lambda body: body.update(python_name=EDGE_ATTR))
        if enabled("edge_domain"):
            edge.domain = [node_cls]
        if enabled("edge_range"):
            edge.range = [node_cls]
        for j, value in enumerate(o.no_children):
            if enabled("no_children", j):
                classes[value].is_a.append(Not(edge.some(Thing)))
        defined = {}
        for j, d in enumerate(o.defined):
            defined[d.name] = types.new_class(d.name, (Thing,))
            if enabled("defined_equivalence", j):
                defined[d.name].equivalent_to.append(definition(d.kind, node_cls, classes.get(d.cls), edge, closure))
        keys, by_key = {}, {}
        for j, (key, values) in enumerate(graph.nodes.items()):
            if active_axioms is None:
                asserted = [classes[v] for v in sorted(values) if v in classes] or [node_cls]
            else:
                known = [(i, value) for i, value in enumerate(o.classes) if value in values]
                asserted = [classes[v] for i, v in known if enabled("node_type", j, i)]
                if not known and enabled("node_type", j, -1):
                    asserted = [node_cls]
                asserted = asserted or [Thing]
            ind = asserted[0](f"n{len(keys)}", namespace=individuals)
            ind.is_a.extend(asserted[1:])
            keys[ind.iri], by_key[key] = key, ind
        node_iris = set(keys)
        for key in graph.outside():
            ind = Thing(f"n{len(keys)}", namespace=individuals)
            keys[ind.iri], by_key[key] = key, ind
        for j, (parent, child) in enumerate(graph.edges):
            if enabled("edge_assertion", j):
                getattr(by_key[parent], EDGE_ATTR).append(by_key[child])
    return _Model(world, closure, defined, keys, node_iris)


def missing_axioms(cfg, world) -> list[str]:
    """The ontology.no_children entries whose axiom the ontology in world lacks. It is looked up under the names the
    configuration gives, whatever build() did: a rule that never reaches HermiT is a rule every row satisfies."""
    from owlready2 import Not, Thing
    o = cfg.ontology
    base = o.iri or naming.DEFAULT_IRI
    edge = world[base + naming.owl_edge_property(o.hierarchy)]

    def holds(cls) -> bool:
        return cls is not None and edge is not None and Not(edge.some(Thing)) in cls.is_a
    return [f"ontology.no_children[{j}]" for j, value in enumerate(o.no_children) if not holds(world[base + o.classes[value]])]


HERMIT_TIMEOUT_S = 600            # the default of verify.hermit_timeout_s


class _InputAddress:
    """What owlready2.reasoning sees as `subprocess` during one HermiT run: the real module, except that the address of
    the input file is percent-encoded before the program starts.

    owlready2 0.51 writes "file:///" and the bare path. HermiT rejects such an address when the path holds a space, %,
    [, ], {, }, ^ or a backtick, and Java on Windows loses letters outside the system's code page. The file is found by
    its own name, which needs no encoding, so an address that a later owlready2 encodes itself is not encoded twice.
    """
    def __init__(self, module, directory):
        self._module, self._directory = module, Path(directory)

    def __getattr__(self, name):
        value = getattr(self._module, name)
        if name not in ("check_output", "run", "Popen"):
            return value
        return lambda command, *args, **kwargs: value([self._encoded(a) for a in command], *args, **kwargs)

    def _encoded(self, argument):
        if not isinstance(argument, str) or not argument.startswith("file:"):
            return argument
        file = self._directory / argument.rsplit("/", 1)[-1]
        if not file.is_file():
            return argument
        return "file:///" + urllib.parse.quote(os.fsencode(file.as_posix()), safe="/:")


class _Canary:
    """Axioms of one run's own, with two inferences that only a reasoner that read the file can return.

    a step b, b step c, step below the transitive reach, and SxcCanaryReader equivalent to "step some Thing" entail
    a reach c and a in SxcCanaryReader; the file states neither. They are the two kinds of inference the stage reads
    (property values for the closure, class membership for the defined classes). The namespace has a random part, so
    an answer kept from another run does not count, and shares no name with the ontology, so neither side entails
    anything about the other.
    """
    def __init__(self, world):
        from owlready2 import ObjectProperty, Thing, TransitiveProperty
        self.onto = world.get_ontology(f"http://sxc-canary.invalid/{secrets.token_hex(8)}#")
        with self.onto:
            reach = types.new_class("sxc_canary_reach", (ObjectProperty, TransitiveProperty))
            step = types.new_class("sxc_canary_step", (reach,))
            self.reader = types.new_class("SxcCanaryReader", (Thing,))
            self.reader.equivalent_to.append(step.some(Thing))
            self.a, b, self.c = Thing("a"), Thing("b"), Thing("c")
            self.a.sxc_canary_step.append(b)
            b.sxc_canary_step.append(self.c)
        self.entities = [self.a, b, self.c, self.reader, step, reach]

    def answered(self) -> bool:
        return self.c in self.a.sxc_canary_reach and self.reader in self.a.is_a

    def remove(self) -> None:
        from owlready2 import destroy_entity
        for entity in self.entities:
            destroy_entity(entity)       # inferred statements about it too, which are stored in another ontology
        self.onto.destroy()


def hermit(world, java: str, timeout: int = HERMIT_TIMEOUT_S) -> tuple[bool, int]:
    """(consistent, milliseconds) of one HermiT run in a private temporary directory, removed afterwards.

    Raises ReasonerError when HermiT gives no answer and OntologyNotRead when it ends normally without the inferences
    of _Canary. An inconsistent answer needs no such proof: a reasoner that read nothing finds nothing inconsistent.
    Everything replaced in owlready2 and tempfile is put back, and the canary is taken out of the world, on every path.
    """
    import owlready2
    import owlready2.reasoning as reasoning
    previous = owlready2.JAVA_EXE, tempfile.tempdir
    has_kargs = hasattr(reasoning, "_subprocess_kargs")
    prev_kargs = dict(getattr(reasoning, "_subprocess_kargs", {}))
    prev_module = getattr(reasoning, "subprocess", None)
    canary = _Canary(world)
    private = tempfile.mkdtemp(prefix="sxc_hermit_")
    owlready2.JAVA_EXE, tempfile.tempdir = java, private
    if has_kargs:
        reasoning._subprocess_kargs = {**prev_kargs, "timeout": timeout}
    if prev_module is not None:
        reasoning.subprocess = _InputAddress(prev_module, private)
    started = time.monotonic()
    try:
        owlready2.sync_reasoner_hermit(world, infer_property_values=True, debug=0)
        consistent = canary.answered()
        if not consistent:
            raise OntologyNotRead()
    except owlready2.OwlReadyInconsistentOntologyError:
        consistent = False
    except (owlready2.OwlReadyJavaError, subprocess.TimeoutExpired, OSError) as e:
        raise ReasonerError(type(e).__name__) from e
    finally:
        owlready2.JAVA_EXE, tempfile.tempdir = previous
        if has_kargs:
            reasoning._subprocess_kargs = prev_kargs
        if prev_module is not None:
            reasoning.subprocess = prev_module
        shutil.rmtree(private, ignore_errors=True)
        canary.remove()
    return consistent, int((time.monotonic() - started) * 1000)


def _closure(model: _Model, graph: Graph) -> set:
    """Canonical pairs: the inferred <h>_plus values united with the asserted <h> edges."""
    inferred = {(model.keys[a.iri], model.keys[b.iri]) for a, b in model.closure.get_relations()}
    return {(canon.key(a), canon.key(d)) for a, d in inferred | set(graph.edges)}


def _members(model: _Model, cls) -> tuple[set, int]:
    """(canonical keys of the node-table members, number of members outside the node table) of a defined class."""
    found = {ind.iri for ind in cls.instances()}
    return {canon.key(model.keys[i]) for i in found & model.node_iris}, len(found - model.node_iris)


def reason(cfg, graph: Graph, java: str) -> Reasoned:
    """Build the ontology, run HermiT and read its answers (closure pairs and defined-class members when consistent).
    Raises ReasonerError when HermiT gives no answer (OntologyNotRead when it did not read the ontology, AxiomMissing
    when the ontology would not hold every ontology.no_children rule)."""
    model = build(cfg, graph)
    try:
        missing = missing_axioms(cfg, model.world)
        if missing:
            raise AxiomMissing(", ".join(missing))
        consistent, ms = hermit(model.world, java, cfg.verify.hermit_timeout_s)
        r = Reasoned(consistent, len(model.keys), len(model.node_iris), len(model.keys) - len(model.node_iris),
                     len(graph.edges), ms)
        if consistent:
            r.closure = _closure(model, graph)
            for name, cls in model.defined.items():
                r.members[name], r.outside[name] = _members(model, cls)
        return r
    finally:
        with contextlib.suppress(Exception):
            model.world.close()


def save_ontology(cfg, graph: Graph, path) -> Path:
    """Save the generated ontology to ``path`` (RDF/XML) for external
    reasoners and scanners. Keep the logical axioms of reason() and
    declare the annotation Owlready2 uses for Python property aliases.
    Returns the path. Raises whatever owlready2 raises when it cannot save.
    """
    from owlready2 import AnnotationProperty
    model = build(cfg, graph)
    try:
        base = cfg.ontology.iri or naming.DEFAULT_IRI
        onto = model.world.get_ontology(base)
        # Owlready2 emits python_name on edge and closure. OWL 2 DL requires
        # its declaration in the exported document, even for annotations.
        with onto.get_namespace("http://www.lesfleursdunormal.fr/static/_downloads/owlready_ontology.owl#"):
            types.new_class("python_name", (AnnotationProperty,))
        onto.save(file=str(path))
        return Path(path)
    finally:
        with contextlib.suppress(Exception):
            model.world.close()
