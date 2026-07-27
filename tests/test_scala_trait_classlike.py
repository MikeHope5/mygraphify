"""Regression tests: Scala `trait` recognized as a class-like container.

`trait_definition` is tree-sitter-scala's own node kind for `trait Foo { ... }`,
distinct from `class_definition`/`object_definition`. It was absent from
`_SCALA_CONFIG.class_types`, so `walk()`'s class-node branch never matched a
trait: no node represented the trait itself, its `extends_clause` heritage was
never evaluated (no `inherits`/`mixes_in` edges), and every member underneath
it fell to the generic "default: recurse" branch, which resets
`parent_class_nid` to `None` — so a trait's own `val`/`def` surfaced (if at
all) as if it belonged to the file, not the trait. A trait uses the same
`template_body` shape already declared in `body_fallback_child_types`, so
recognizing it needs no new handler: the existing heritage/field-reference
code that already runs for `class_definition`/`object_definition` picks it up
unchanged.

Recognizing a third class-like Scala node kind exposes a second, independent
gap: node ids are computed from `(file stem, namespace, name)` alone, with no
notion of node *kind*. A `trait Foo` and a same-named companion `object Foo`
(Scala's standard typeclass/factory idiom) — or, as it turns out, a plain
`class Foo` and companion `object Foo` pair, which was already possible
*before* this file's fix and is arguably Scala's single most common pattern —
compute the identical id. Without a guard, the second one silently collides
onto the first's node: both still get walked with that shared id as
`parent_class_nid`, so their members merge onto one node with nothing left in
the graph to tell the two real definitions apart. The tests below pin the
positive path, the id-collision guard (both the newly-possible trait case and
the pre-existing class/object case), its explicit precedence rule, and its
one honestly-scoped residual: a same-named *external* reference still
resolves to whichever definition kept the plain id.
"""
from __future__ import annotations

from pathlib import Path

import networkx as nx

from graphify.affected import affected_nodes
from graphify.extract import _file_stem, _make_id, extract


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _node(result: dict, file: str, sym: str) -> dict | None:
    nid = _make_id(_file_stem(Path(file)), sym)
    return next((n for n in result["nodes"] if n["id"] == nid), None)


def _has_node(result: dict, file: str, sym: str) -> bool:
    return _node(result, file, sym) is not None


def _edges(result: dict, relation: str) -> list[dict]:
    return [e for e in result["edges"] if e["relation"] == relation]


def _label_of(result: dict, node_id: str) -> str:
    return next((n["label"] for n in result["nodes"] if n["id"] == node_id), node_id)


def _owners_of_relation(result: dict, relation: str, target_substr: str) -> set[str]:
    """Source-node labels of every `relation` edge whose target label contains
    `target_substr` — used to check which node a member (method/field ref)
    ended up attached to."""
    return {
        _label_of(result, e["source"])
        for e in _edges(result, relation)
        if target_substr in _label_of(result, e["target"])
    }


def _to_digraph(result: dict) -> nx.DiGraph:
    g = nx.DiGraph()
    for n in result["nodes"]:
        g.add_node(n["id"], **n)
    for e in result["edges"]:
        g.add_edge(e["source"], e["target"], relation=e["relation"])
    return g


# ── Positive: a trait becomes its own class-like node ──────────────────────

def test_bare_trait_is_a_node(tmp_path):
    f = _write(tmp_path / "src" / "Marker.scala",
               "package demo\n\ntrait Marker\n")
    r = extract([f], cache_root=tmp_path)
    assert _has_node(r, "src/Marker.scala", "Marker")


def test_trait_heritage_splits_inherits_and_mixes_in_onto_real_nodes(tmp_path):
    f = _write(tmp_path / "src" / "Widget.scala",
               "package demo\n\n"
               "trait Drawable\n"
               "trait Loggable\n\n"
               "trait Widget extends Drawable with Loggable\n")
    r = extract([f], cache_root=tmp_path)
    inherits = {(_label_of(r, e["source"]), _label_of(r, e["target"])) for e in _edges(r, "inherits")}
    mixes_in = {(_label_of(r, e["source"]), _label_of(r, e["target"])) for e in _edges(r, "mixes_in")}
    assert ("Widget", "Drawable") in inherits
    assert ("Widget", "Loggable") in mixes_in
    # Before the fix these targets only existed as sourceless stubs
    # (`ensure_named_node`, source_file=""); recognizing trait_definition
    # gives them real nodes with a real source_file/source_location.
    drawable = _node(r, "src/Widget.scala", "Drawable")
    loggable = _node(r, "src/Widget.scala", "Loggable")
    assert drawable is not None and drawable["source_file"] == "src/Widget.scala"
    assert loggable is not None and loggable["source_file"] == "src/Widget.scala"


def test_class_extending_a_trait_still_resolves_to_the_real_trait_node(tmp_path):
    """Guard against regressing the direction that already partially worked:
    a class's `extends TraitName` must still land on the trait's own node,
    not on some disambiguated/salted id it never had a reason to get."""
    f = _write(tmp_path / "src" / "Impl.scala",
               "package demo\n\n"
               "trait Api\n\n"
               "class Impl extends Api\n")
    r = extract([f], cache_root=tmp_path)
    inherits = {(_label_of(r, e["source"]), _label_of(r, e["target"])) for e in _edges(r, "inherits")}
    assert ("Impl", "Api") in inherits
    api = _node(r, "src/Impl.scala", "Api")
    assert api is not None and api["source_location"] == "L3"


def test_trait_member_field_and_method_attach_to_the_trait_not_the_file(tmp_path):
    """Secondary path: parent_class_nid propagation into a trait body.

    Before the fix a trait's members fell to the generic recurse branch,
    which resets parent_class_nid to None, so this val/def pair would have
    surfaced as if it belonged to the file, not to Repo.
    """
    f = _write(tmp_path / "src" / "Repo.scala",
               "package demo\n\n"
               "case class Settings(name: String)\n\n"
               "trait Repo {\n"
               "  val settings: Settings = Settings(\"default\")\n"
               "  def describe(): String = settings.name\n"
               "}\n")
    r = extract([f], cache_root=tmp_path)
    field_refs = {(_label_of(r, e["source"]), _label_of(r, e["target"]))
                  for e in _edges(r, "references") if e.get("context") == "field"}
    assert ("Repo", "Settings") in field_refs
    method_owners = _owners_of_relation(r, "method", "describe")
    assert method_owners == {"Repo"}


# ── Negative space: distinct names never cross-contaminate ─────────────────

def test_distinct_named_trait_and_object_stay_independent(tmp_path):
    f = _write(tmp_path / "src" / "Pair.scala",
               "package demo\n\n"
               "trait Reader { def read(): String = \"r\" }\n"
               "object Writer { def write(): String = \"w\" }\n")
    r = extract([f], cache_root=tmp_path)
    reader = _node(r, "src/Pair.scala", "Reader")
    writer = _node(r, "src/Pair.scala", "Writer")
    assert reader is not None and writer is not None
    assert reader["id"] != writer["id"]
    assert _owners_of_relation(r, "method", "read") == {"Reader"}
    assert _owners_of_relation(r, "method", "write") == {"Writer"}


# ── The id-collision guard: same name, different kind ───────────────────────

def test_same_name_trait_and_companion_object_get_distinct_nodes(tmp_path):
    """Must NOT happen: a trait and its same-named companion object silently
    merging into one node (each definition's own method attributed to the
    other, or lost). This is the collision a naive `trait_definition`-only
    fix would introduce for every `trait Foo` + `object Foo` pair — Scala's
    standard typeclass/service-instance idiom."""
    f = _write(tmp_path / "src" / "Greeter.scala",
               "package demo\n\n"
               "trait Greeter { def greet(): String = \"hi\" }\n"
               "object Greeter { def default(): String = \"default\" }\n")
    r = extract([f], cache_root=tmp_path)
    greeter_nodes = [n for n in r["nodes"] if n["label"] == "Greeter"]
    assert len(greeter_nodes) == 2, "trait Greeter and object Greeter must not collapse to one node"
    assert len({n["id"] for n in greeter_nodes}) == 2
    # Each definition's own method belongs to exactly its own node, never both.
    assert _owners_of_relation(r, "method", "greet") == {"Greeter"}
    assert _owners_of_relation(r, "method", "default") == {"Greeter"}
    greet_owner = next(e["source"] for e in _edges(r, "method") if "greet" in _label_of(r, e["target"]))
    default_owner = next(e["source"] for e in _edges(r, "method") if "default" in _label_of(r, e["target"]))
    assert greet_owner != default_owner


def test_same_name_class_and_companion_object_get_distinct_nodes(tmp_path):
    """The same collision, pre-existing and independent of trait recognition:
    class_definition and object_definition were both already in class_types
    before this fix, and already shared this bug for Scala's single most
    common pattern (`case class Foo` + companion `object Foo`)."""
    f = _write(tmp_path / "src" / "Point.scala",
               "package demo\n\n"
               "case class Point(x: Int, y: Int) { def norm(): Int = x + y }\n"
               "object Point { def origin(): Point = Point(0, 0) }\n")
    r = extract([f], cache_root=tmp_path)
    point_nodes = [n for n in r["nodes"] if n["label"] == "Point"]
    assert len(point_nodes) == 2, "case class Point and companion object Point must not collapse to one node"
    assert _owners_of_relation(r, "method", "norm") == {"Point"}
    assert _owners_of_relation(r, "method", "origin") == {"Point"}
    norm_owner = next(e["source"] for e in _edges(r, "method") if "norm" in _label_of(r, e["target"]))
    origin_owner = next(e["source"] for e in _edges(r, "method") if "origin" in _label_of(r, e["target"]))
    assert norm_owner != origin_owner


def test_collision_guard_precedence_is_source_order_not_incidental(tmp_path):
    """Explicit determinism contract: whichever definition appears FIRST in
    source order keeps the plain (unsuffixed) id; the later one gets salted.
    Pin both orderings so this reads as a rule, not an accident of Python
    dict/set iteration order."""
    trait_first = _write(tmp_path / "a" / "TraitFirst.scala",
                          "package demo\n\n"
                          "trait Svc { def run(): String = \"t\" }\n"
                          "object Svc { def make(): String = \"o\" }\n")
    r1 = extract([trait_first], cache_root=tmp_path / "a")
    plain_id_1 = _make_id(_file_stem(Path("TraitFirst.scala")), "Svc")
    owner_of_plain_id_1 = next(n["label"] for n in r1["nodes"] if n["id"] == plain_id_1)
    assert owner_of_plain_id_1 == "Svc"
    run_owner = next(e["source"] for e in _edges(r1, "method") if "run" in _label_of(r1, e["target"]))
    assert run_owner == plain_id_1  # the trait (first) kept the plain id

    object_first = _write(tmp_path / "b" / "ObjectFirst.scala",
                           "package demo\n\n"
                           "object Svc { def make(): String = \"o\" }\n"
                           "trait Svc { def run(): String = \"t\" }\n")
    r2 = extract([object_first], cache_root=tmp_path / "b")
    plain_id_2 = _make_id(_file_stem(Path("ObjectFirst.scala")), "Svc")
    make_owner = next(e["source"] for e in _edges(r2, "method") if "make" in _label_of(r2, e["target"]))
    assert make_owner == plain_id_2  # the object (first, this time) kept the plain id


def test_warm_cache_rerun_keeps_the_disambiguated_shape(tmp_path):
    """extract() persists a per-file cache under cache_root; a second run on
    unchanged sources must read back the same disambiguated node count, not
    silently fall back to a stale pre-guard shape or re-collide on replay."""
    f = _write(tmp_path / "src" / "Greeter.scala",
               "package demo\n\n"
               "trait Greeter { def greet(): String = \"hi\" }\n"
               "object Greeter { def default(): String = \"default\" }\n")
    cold = extract([f], cache_root=tmp_path)
    warm = extract([f], cache_root=tmp_path)
    cold_ids = sorted(n["id"] for n in cold["nodes"] if n["label"] == "Greeter")
    warm_ids = sorted(n["id"] for n in warm["nodes"] if n["label"] == "Greeter")
    assert len(cold_ids) == 2
    assert cold_ids == warm_ids


# ── Honest residual: external bare-name references stay ambiguous ──────────

def test_external_reference_to_an_ambiguous_name_resolves_to_the_plain_id_holder(tmp_path):
    """Known limitation, pinned rather than left implicit: the collision guard
    stops the two real definitions from merging into one node, but a *bare*
    external reference to the shared name (`Greeter` used as a type elsewhere)
    still has only one textual name to resolve against, so it lands on
    whichever definition kept the plain id — same inherent ambiguity any
    same-named pair of top-level Scala symbols already has, not something
    this guard can fully resolve without real type information.
    """
    f = _write(tmp_path / "src" / "Uses.scala",
               "package demo\n\n"
               "trait Greeter { def greet(): String = \"hi\" }\n"
               "object Greeter { def default(): String = \"default\" }\n\n"
               "class Caller { def call(): Greeter = null }\n")
    r = extract([f], cache_root=tmp_path)
    plain_id = _make_id(_file_stem(Path("src/Uses.scala")), "Greeter")
    return_type_targets = {e["target"] for e in _edges(r, "references") if e.get("context") == "return_type"}
    assert plain_id in return_type_targets


# ── Consumer secondary path: graphify affected traverses through a trait ───

def test_affected_traverses_mixes_in_edge_through_a_real_trait_node(tmp_path):
    f = _write(tmp_path / "src" / "Widget.scala",
               "package demo\n\n"
               "trait Base\n"
               "trait Loggable\n\n"
               "trait Widget extends Base with Loggable\n")
    r = extract([f], cache_root=tmp_path)
    graph = _to_digraph(r)
    loggable_id = _make_id(_file_stem(Path("src/Widget.scala")), "Loggable")
    hits = affected_nodes(graph, loggable_id, relations=("mixes_in", "inherits"), depth=2)
    assert any(_label_of(r, h.node_id) == "Widget" and h.via_relation == "mixes_in" for h in hits)
