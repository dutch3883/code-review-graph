"""A Scala import is linked to the package that declares what it names.

``import app.model.Color`` names a type by its package, and Scala does not tie a type to
a file name, so the import edge keeps its dotted text. Nothing recorded which package a
file declares, so ``importers_of`` a Scala type or file answered nothing and a changed
Scala file never reached the files importing it.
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
