"""A Scala import is linked to the package that declares what it names.

``import app.model.Color`` names a type by its package, and Scala does not tie a type to
a file name, so the import edge keeps its dotted text. Nothing recorded which package a
file declares, so ``importers_of`` a Scala type or file answered nothing and a changed
Scala file never reached the files importing it.

A use of a type (``c: Color``, ``List[Color]``, ``Color.RED``, ``case Color.RED``,
``case c: Color``) is not call syntax, so no edge recorded it and ``references_to`` a
Scala type answered nothing. Each use is now one REFERENCES edge, bound to the type
the file's imports and package mean, never to a type that only shares the name.
"""

from pathlib import Path

import pytest

from code_review_graph.parser import CodeParser
from code_review_graph.tools._common import _get_store
from code_review_graph.tools.build import build_or_update_graph
from code_review_graph.tools.query import get_impact_radius, query_graph

_SHAPES = """\
package app.model

enum Color {
  case RED, BLUE
}

class Shape(val color: Color)
"""

_OTHER_SHAPES = """\
package other.model

enum Color {
  case GREEN
}
"""

_REPO = {
    "model/Shapes.scala": _SHAPES,
    "other/Shapes.scala": _OTHER_SHAPES,
    "model/Neighbour.scala": (
        "package app.model\n\nclass Neighbour {\n  def paint(c: Color): Color = c\n}\n"
    ),
    "use/Plain.scala": (
        "package app.use\n\nimport app.model.Color\n\nclass Plain(val c: Color)\n"
    ),
    "use/Braces.scala": (
        "package app.use\n\nimport app.model.{Color, Shape}\n\nclass Braces(val c: Color)\n"
    ),
    "use/MultiLine.scala": (
        "package app.use\n\nimport app.model.{\n  Color,\n  Shape\n}\n\n"
        "class MultiLine(val c: Color)\n"
    ),
    "use/Renamed.scala": (
        "package app.use\n\nimport app.model.{Color as Paint}\n\nclass Renamed(val c: Paint)\n"
    ),
    "use/Arrow.scala": (
        "package app.use\n\nimport app.model.{Color => Tint}\n\nclass Arrow(val c: Tint)\n"
    ),
    "use/Wildcard.scala": (
        "package app.use\n\nimport app.model.*\n\nclass Wildcard(val c: Color)\n"
    ),
    "use/Underscore.scala": (
        "package app.use\n\nimport app.model._\n\nclass Underscore(val c: Color)\n"
    ),
    "use/ShapeOnly.scala": (
        "package app.use\n\nimport app.model.Shape\n\nclass ShapeOnly(val s: Shape)\n"
    ),
    "use/OtherColor.scala": (
        "package app.use\n\nimport other.model.Color\n\nclass OtherColor(val c: Color)\n"
    ),
}

_EXPLICIT_COLOR_IMPORTERS = {
    "use/Plain.scala", "use/Braces.scala", "use/MultiLine.scala",
    "use/Renamed.scala", "use/Arrow.scala",
}
_WILDCARD_IMPORTERS = {"use/Wildcard.scala", "use/Underscore.scala"}


def _file_extra(source: str) -> dict:
    nodes, _ = CodeParser().parse_bytes(Path("/repo/Main.scala"), source.encode("utf-8"))
    return next(n.extra for n in nodes if n.kind == "File")


def _imports(source: str) -> list[tuple[str, str | None]]:
    _, edges = CodeParser().parse_bytes(Path("/repo/Main.scala"), source.encode("utf-8"))
    return [
        (e.target, e.extra.get("scala_alias"))
        for e in edges if e.kind == "IMPORTS_FROM"
    ]


def _build(root: Path, files: dict[str, str]) -> None:
    (root / ".git").mkdir()
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    assert build_or_update_graph(full_rebuild=True, repo_root=str(root))["status"] == "ok"


def _absolute(root: Path, relative: str) -> str:
    return (root.resolve() / relative).as_posix()


def _importers(root: Path, target: str) -> dict[str, str | None]:
    """Importing file (relative) -> the package it imports wholesale, if that is how."""
    result = query_graph("importers_of", _absolute(root, target), repo_root=str(root))
    assert result["status"] == "ok", result
    prefix = root.resolve().as_posix() + "/"
    return {
        row["importer"].removeprefix(prefix): row.get("via_package")
        for row in result["results"]
    }


@pytest.mark.parametrize("source, packages", [
    ("package app.model\n\nclass A\n", ["app.model"]),
    ("package app\npackage model\n\nclass A\n", ["app.model"]),
    ("package app\n\nclass A\n\npackage model\n\nclass B\n", ["app", "app.model"]),
    ("package app\n\npackage object model {\n  def helper = 1\n}\n", ["app", "app.model"]),
    ("package app.model {\n  class A\n}\npackage other {\n  class B\n}\n",
     ["app.model", "other"]),
    ("package outer {\n  package inner {\n    class A\n  }\n}\n", ["outer.inner"]),
    ("package app.model:\n  class A\n", ["app.model"]),
])
def test_the_file_node_records_the_packages_it_declares(source, packages):
    assert _file_extra(source).get("scala_packages") == packages


def test_a_file_without_a_package_clause_records_none():
    assert "scala_packages" not in _file_extra("class A\n")


@pytest.mark.parametrize("statement, imports", [
    ("import app.model.Color", [("app.model.Color", None)]),
    ("import app.model.{Color, Shape}",
     [("app.model.Color", None), ("app.model.Shape", None)]),
    ("import app.model.{\n  Color,\n  Shape\n}",
     [("app.model.Color", None), ("app.model.Shape", None)]),
    ("import app.model.{Color as Paint, Shape => Form, Size}",
     [("app.model.Color", "Paint"), ("app.model.Shape", "Form"), ("app.model.Size", None)]),
    ("import app.model.Color as Tint", [("app.model.Color", "Tint")]),
    ("import app.a.X, app.b.Y", [("app.a.X", None), ("app.b.Y", None)]),
    ("import app.c.{P, Q}, app.d.*",
     [("app.c.P", None), ("app.c.Q", None), ("app.d.*", None)]),
    ("import app.model.*", [("app.model.*", None)]),
    ("import app.old._", [("app.old.*", None)]),
    ("import app.model.{Color, *}", [("app.model.Color", None), ("app.model.*", None)]),
    ("import app.model.{Hidden => _, *}", [("app.model.*", None)]),
    ("import app.model.given", [("app.model.*", None)]),
])
def test_each_import_shape_names_what_it_imports(statement, imports):
    assert _imports(f"package app.use\n\n{statement}\n\nclass A\n") == imports


def test_importers_of_a_type_are_the_files_importing_it_by_name_or_by_package(tmp_path):
    _build(tmp_path, _REPO)

    importers = _importers(tmp_path, "model/Shapes.scala::Color")

    assert importers == {
        **{rel: None for rel in _EXPLICIT_COLOR_IMPORTERS},
        **{rel: "app.model" for rel in _WILDCARD_IMPORTERS},
    }


def test_importers_of_a_type_leave_out_a_same_named_type_of_another_package(tmp_path):
    _build(tmp_path, _REPO)

    assert set(_importers(tmp_path, "other/Shapes.scala::Color")) == {"use/OtherColor.scala"}


def test_importers_of_a_file_import_any_of_its_types_or_its_package(tmp_path):
    _build(tmp_path, _REPO)

    importers = _importers(tmp_path, "model/Shapes.scala")

    assert importers == {
        **{rel: None for rel in _EXPLICIT_COLOR_IMPORTERS | {"use/ShapeOnly.scala"}},
        **{rel: "app.model" for rel in _WILDCARD_IMPORTERS},
    }


def test_a_changed_file_reaches_the_files_importing_from_its_package(tmp_path):
    _build(tmp_path, _REPO)

    result = get_impact_radius(
        changed_files=["model/Shapes.scala"], repo_root=str(tmp_path), max_files=100,
    )

    assert result["status"] == "ok", result
    impacted = {Path(path).name for path in result["impacted_files"]}
    assert {"Plain.scala", "Renamed.scala", "Wildcard.scala", "ShapeOnly.scala"} <= impacted
    assert "OtherColor.scala" not in impacted


def test_import_evidence_names_the_files_declaring_an_imported_package(tmp_path):
    _build(tmp_path, {
        **_REPO,
        "use/TwoWildcards.scala": (
            "package app.use\n\nimport app.model.*\nimport other.model.*\n\nclass Two\n"
        ),
    })
    shapes = _absolute(tmp_path, "model/Shapes.scala")
    other_shapes = _absolute(tmp_path, "other/Shapes.scala")

    store, _ = _get_store(repo_root=str(tmp_path))
    try:
        imported_files, _, raw_imports = store._import_evidence()
    finally:
        store.close()

    assert shapes in imported_files[_absolute(tmp_path, "use/Plain.scala")]
    assert shapes in imported_files[_absolute(tmp_path, "use/Wildcard.scala")]
    assert other_shapes not in imported_files[_absolute(tmp_path, "use/Plain.scala")]
    assert imported_files[_absolute(tmp_path, "use/OtherColor.scala")] >= {other_shapes}
    assert shapes not in imported_files[_absolute(tmp_path, "use/OtherColor.scala")]
    assert {"app.model.*", "other.model.*"} <= set(
        raw_imports[_absolute(tmp_path, "use/TwoWildcards.scala")].values()
    )


_COLOR_WITH_COMPANION = """\
package app.model

enum Color {
  case RED, BLUE
}

object Color {
  val default: Color = RED
}
"""


def _references(source: str) -> list[tuple[str, str]]:
    _, edges = CodeParser().parse_bytes(Path("/repo/Main.scala"), source.encode("utf-8"))
    return [
        (e.source.removeprefix("/repo/"), e.target.removeprefix("/repo/"))
        for e in edges if e.kind == "REFERENCES"
    ]


def _referrers(root: Path, target: str) -> set[str]:
    result = query_graph("references_to", _absolute(root, target), repo_root=str(root))
    assert result["status"] == "ok", result
    prefix = root.resolve().as_posix() + "/"
    return {row["qualified_name"].removeprefix(prefix) for row in result["results"]}


def _unbound_references(root: Path, name: str) -> list[str]:
    store, _ = _get_store(repo_root=str(root))
    try:
        return [
            e.source_qualified
            for e in store.iter_edges_by_target_name(name, kind="REFERENCES")
        ]
    finally:
        store.close()


@pytest.mark.parametrize("use, referrer", [
    ("class Painter {\n  def paint(): Unit = {\n    val chosen = Color.RED\n  }\n}\n",
     "Painter.scala::Painter.paint"),
    ("class Painter {\n  def paint(c: Color): Unit = ()\n}\n",
     "Painter.scala::Painter.paint"),
    ("class Painter {\n  def paint(cs: List[Color]): Unit = ()\n}\n",
     "Painter.scala::Painter.paint"),
    ("class Painter extends Base[Color]\n", "Painter.scala::Painter"),
    ("class Painter {\n  def paint(c: Any): Int = c match {\n"
     "    case Color.RED => 1\n    case _ => 0\n  }\n}\n",
     "Painter.scala::Painter.paint"),
    ("class Painter {\n  def paint(c: Any): Int = c match {\n"
     "    case v: Color => 1\n    case _ => 0\n  }\n}\n",
     "Painter.scala::Painter.paint"),
    ("def paint(c: Color): Unit = ()\n", "Painter.scala::paint"),
    ("val chosen: Color = Color.BLUE\n", "Painter.scala"),
])
def test_each_use_of_a_type_references_it_from_the_enclosing_definition(
    tmp_path, use, referrer,
):
    _build(tmp_path, {
        "model/Shapes.scala": _SHAPES,
        "use/Painter.scala": f"package app.use\n\nimport app.model.Color\n\n{use}",
    })

    assert _referrers(tmp_path, "model/Shapes.scala::Color") == {
        "model/Shapes.scala::Shape", f"use/{referrer}",
    }


def test_a_type_is_referenced_however_the_file_reaches_it(tmp_path):
    _build(tmp_path, _REPO)

    assert _referrers(tmp_path, "model/Shapes.scala::Color") == {
        "model/Shapes.scala::Shape",
        "model/Neighbour.scala::Neighbour.paint",
        "use/Plain.scala::Plain",
        "use/Braces.scala::Braces",
        "use/MultiLine.scala::MultiLine",
        "use/Renamed.scala::Renamed",
        "use/Arrow.scala::Arrow",
        "use/Wildcard.scala::Wildcard",
        "use/Underscore.scala::Underscore",
    }


def test_a_same_named_type_of_another_package_is_not_referenced(tmp_path):
    _build(tmp_path, _REPO)

    assert _referrers(tmp_path, "other/Shapes.scala::Color") == {
        "use/OtherColor.scala::OtherColor",
    }


def test_a_type_and_its_companion_object_answer_with_the_same_references(tmp_path):
    _build(tmp_path, {
        "model/Shapes.scala": _COLOR_WITH_COMPANION,
        "use/TypeUse.scala": (
            "package app.use\n\nimport app.model.Color\n\nclass TypeUse(val c: Color)\n"
        ),
        "use/ObjectUse.scala": (
            "package app.use\n\nimport app.model.Color\n\n"
            "class ObjectUse {\n  def pick() = Color.default\n}\n"
        ),
    })

    store, _ = _get_store(repo_root=str(tmp_path))
    try:
        declarations = [
            n.qualified_name.removeprefix(tmp_path.resolve().as_posix() + "/")
            for n in store.get_nodes_by_name("Color")
        ]
    finally:
        store.close()

    enum, companion = declarations
    assert enum == "model/Shapes.scala::Color"
    for declaration in declarations:
        assert _referrers(tmp_path, declaration) == {
            companion,
            "use/TypeUse.scala::TypeUse",
            "use/ObjectUse.scala::ObjectUse.pick",
        }


def test_a_use_that_two_types_could_answer_references_neither(tmp_path):
    _build(tmp_path, {
        "model/Shapes.scala": "package app.model\n\nenum Color {\n  case RED\n}\n",
        "other/Shapes.scala": _OTHER_SHAPES,
        "use/Both.scala": (
            "package app.use\n\nimport app.model.*\nimport other.model.*\n\n"
            "class Both(val c: Color)\n"
        ),
    })

    assert _referrers(tmp_path, "model/Shapes.scala::Color") == set()
    assert _referrers(tmp_path, "other/Shapes.scala::Color") == set()
    assert _unbound_references(tmp_path, "Color") == []


def test_a_use_of_a_type_from_outside_the_repository_leaves_no_edge(tmp_path):
    _build(tmp_path, {
        "other/Shapes.scala": _OTHER_SHAPES,
        "use/Outside.scala": (
            "package app.use\n\nimport vendor.paint.Color\n\nclass Outside(val c: Color)\n"
        ),
        "use/Unknown.scala": "package app.use\n\nclass Unknown(val c: Color)\n",
    })

    assert _referrers(tmp_path, "other/Shapes.scala::Color") == set()
    assert _unbound_references(tmp_path, "Color") == []
    assert _unbound_references(tmp_path, "vendor.paint.Color") == []


@pytest.mark.parametrize("source", [
    "class Painter {\n  def paint[Color](c: Color): Color = c\n}\n",
    "class Painter[Color](val c: Color)\n",
    "class Painter {\n  def paint(s: String): Option[Int] = None\n}\n",
    "class Painter extends Base with Mixin\n",
    "class Painter {\n  def paint() = Color.valueOf(\"RED\")\n}\n",
])
def test_these_are_not_uses_of_a_type_of_the_repository(tmp_path, source):
    assert _references(f"package app.model\n\n{source}") == []


def test_a_type_parameter_named_like_a_type_does_not_reference_it(tmp_path):
    _build(tmp_path, {
        "model/Shapes.scala": "package app.model\n\nenum Color {\n  case RED\n}\n",
        "model/Generic.scala": (
            "package app.model\n\n"
            "class Generic {\n  def paint[Color](c: Color): Color = c\n}\n"
        ),
    })

    assert _referrers(tmp_path, "model/Shapes.scala::Color") == set()


def test_a_base_type_is_inherited_and_its_type_argument_referenced():
    source = "package app.use\n\nclass Painter extends Base[Color] with Mixin[Shape]\n"

    assert _references(source) == [
        ("Main.scala::Painter", "Color"), ("Main.scala::Painter", "Shape"),
    ]


def test_a_definition_references_a_type_once_however_often_it_uses_it():
    source = (
        "package app.use\n\nclass Painter {\n"
        "  def paint(a: Color, b: Color): Color = Color.RED\n}\n"
    )

    assert _references(source) == [("Main.scala::Painter.paint", "Color")]


def test_an_imported_name_passed_as_a_value_keeps_the_full_name_its_import_gave():
    source = (
        "package app.use\n\nimport app.model.{Color => Tint, helper}\n\n"
        "class Painter {\n  def paint() = register(Tint, helper)\n}\n"
    )

    assert _references(source) == [
        ("Main.scala::Painter.paint", "app.model.Color"),
        ("Main.scala::Painter.paint", "app.model.helper"),
    ]


def test_a_type_declared_in_the_file_is_referenced_without_waiting_for_the_build():
    assert _references(_SHAPES) == [("Main.scala::Shape", "Main.scala::Color")]


@pytest.mark.parametrize("statement", [
    "import app.model.Color.*",
    "import app.model.Color.RED",
    "import app.model.Color.{RED, BLUE}",
])
def test_importing_the_members_of_a_type_imports_and_references_the_type(
    tmp_path, statement,
):
    _build(tmp_path, {
        **_REPO,
        "use/Cases.scala": (
            f"package app.use\n\n{statement}\n\nclass Cases {{\n  def pick() = RED\n}}\n"
        ),
    })

    assert _importers(tmp_path, "model/Shapes.scala::Color")["use/Cases.scala"] is None
    assert "use/Cases.scala" in _importers(tmp_path, "model/Shapes.scala")
    assert "use/Cases.scala" not in _importers(tmp_path, "other/Shapes.scala::Color")
    assert "use/Cases.scala" in _referrers(tmp_path, "model/Shapes.scala::Color")
    assert "use/Cases.scala::Cases.pick" not in _referrers(
        tmp_path, "model/Shapes.scala::Color",
    )


def test_a_java_import_of_a_scala_type_is_evidence_for_its_file(tmp_path):
    _build(tmp_path, {
        **_REPO,
        "client/Client.java": (
            "package app.client;\n\nimport app.model.Color;\n\nclass Client {}\n"
        ),
    })

    store, _ = _get_store(repo_root=str(tmp_path))
    try:
        imported_files, _, _ = store._import_evidence()
    finally:
        store.close()

    imported = imported_files[_absolute(tmp_path, "client/Client.java")]
    assert _absolute(tmp_path, "model/Shapes.scala") in imported
    assert _absolute(tmp_path, "other/Shapes.scala") not in imported
