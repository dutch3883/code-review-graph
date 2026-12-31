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

import subprocess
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


def _imports(source: str) -> list[str]:
    _, edges = CodeParser().parse_bytes(Path("/repo/Main.scala"), source.encode("utf-8"))
    return [e.target for e in edges if e.kind == "IMPORTS_FROM"]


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


@pytest.mark.parametrize("source, enclosing", [
    ("package app\npackage use\n\nclass A\n", ["app"]),
    ("package app\npackage use\npackage deep\n\nclass A\n", ["app.use", "app"]),
    ("package outer {\n  package inner {\n    class A\n  }\n}\n", ["outer"]),
    ("package app.use\n\nclass A\n", None),
])
def test_the_file_node_records_the_outer_packages_a_chained_clause_keeps_in_scope(
    source, enclosing,
):
    assert _file_extra(source).get("scala_enclosing_packages") == enclosing


@pytest.mark.parametrize("statement, imports", [
    ("import app.model.Color", ["app.model.Color"]),
    ("import app.model.{Color, Shape}", ["app.model.Color", "app.model.Shape"]),
    ("import app.model.{\n  Color,\n  Shape\n}", ["app.model.Color", "app.model.Shape"]),
    ("import app.model.{Color as Paint, Shape => Form, Size}",
     ["app.model.Color", "app.model.Shape", "app.model.Size"]),
    ("import app.model.Color as Tint", ["app.model.Color"]),
    ("import app.a.X, app.b.Y", ["app.a.X", "app.b.Y"]),
    ("import app.c.{P, Q}, app.d.*", ["app.c.P", "app.c.Q", "app.d.*"]),
    ("import app.model.*", ["app.model.*"]),
    ("import app.old._", ["app.old.*"]),
    ("import app.model.{Color, *}", ["app.model.Color", "app.model.*"]),
    ("import app.model.{Hidden => _, *}", ["app.model.*"]),
    ("import app.model.given", ["app.model.*"]),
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


def test_import_evidence_names_the_files_declaring_what_is_imported(tmp_path):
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

    neighbour = _absolute(tmp_path, "model/Neighbour.scala")
    assert shapes in imported_files[_absolute(tmp_path, "use/Plain.scala")]
    assert neighbour not in imported_files[_absolute(tmp_path, "use/Plain.scala")]
    assert {shapes, neighbour} <= imported_files[_absolute(tmp_path, "use/Wildcard.scala")]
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

    enum, _companion = declarations
    assert enum == "model/Shapes.scala::Color"
    for declaration in declarations:
        assert _referrers(tmp_path, declaration) == {
            "model/Shapes.scala::Color.default",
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


def test_a_use_of_a_type_from_outside_the_repository_answers_for_no_type(tmp_path):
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
    assert _stored_references(tmp_path) == {
        ("use/Outside.scala::Outside", "vendor.paint.Color"),
        ("use/Unknown.scala::Unknown", "Color"),
    }
    store, _ = _get_store(repo_root=str(tmp_path))
    try:
        assert store.count_unresolved_call_sites({"Color"}) == 0
    finally:
        store.close()


@pytest.mark.parametrize("source", [
    "class Painter {\n  def paint[Color](c: Color): Color = c\n}\n",
    "class Painter[Color](val c: Color)\n",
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
    assert _absolute(tmp_path, "model/Neighbour.scala") not in imported
    assert _absolute(tmp_path, "other/Shapes.scala") not in imported


def test_a_scala_file_without_a_package_is_no_import_evidence_for_another_language(tmp_path):
    _build(tmp_path, {
        "helpers.scala": "object helpers {\n  def run(n: Int): Int = n\n}\n",
        "py/use.py": "import helpers\n\n\ndef go():\n    helpers.run(1)\n    run(2)\n",
    })

    assert _call_targets(tmp_path, "py/use.py::go") == {"run"}


def _stored_references(root: Path) -> set[tuple[str, str]]:
    prefix = root.resolve().as_posix() + "/"
    store, _ = _get_store(repo_root=str(root))
    try:
        return {
            (row[0].removeprefix(prefix), row[1].removeprefix(prefix))
            for row in store._conn.execute(
                "SELECT source_qualified, target_qualified FROM edges "
                "WHERE kind = 'REFERENCES'",
            )
        }
    finally:
        store.close()


def _call_targets(root: Path, caller: str) -> set[str]:
    prefix = root.resolve().as_posix() + "/"
    store, _ = _get_store(repo_root=str(root))
    try:
        return {
            row[0].removeprefix(prefix)
            for row in store._conn.execute(
                "SELECT target_qualified FROM edges "
                "WHERE kind = 'CALLS' AND source_qualified = ?",
                (_absolute(root, caller),),
            )
        }
    finally:
        store.close()


def _commit(root: Path) -> None:
    for args in (["add", "-A"], ["commit", "-qm", "change", "--allow-empty"]):
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
            cwd=root, check=True, capture_output=True,
        )


def _build_committed(root: Path, files: dict[str, str]) -> None:
    subprocess.run(["git", "init", "-q"], cwd=root, check=True, capture_output=True)
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    _commit(root)
    assert build_or_update_graph(full_rebuild=True, repo_root=str(root))["status"] == "ok"


def _update(root: Path, files: dict[str, str | None]) -> None:
    """Write *files* (``None`` removes one) and update only what changed since the commit."""
    for rel, text in files.items():
        path = root / rel
        if text is None:
            path.unlink()
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
    assert build_or_update_graph(repo_root=str(root), base="HEAD")["status"] == "ok"
    _commit(root)


def test_importing_one_type_leaves_the_rest_of_its_package_out_of_scope(tmp_path):
    _build(tmp_path, {
        "model/Color.scala": "package app.model\n\nclass Color\n",
        "model/Other.scala": (
            "package app.model\n\nobject Other {\n  def render(): Unit = ()\n}\n\n"
            "object Free {\n  def helper(): Int = 1\n}\n"
        ),
        "use/A.scala": (
            "package app.use\n\nimport app.model.Color\n\n"
            "class A(c: Color) {\n  def go(): Int = {\n    render()\n    helper()\n  }\n}\n"
        ),
        "client/J.java": (
            "package client;\n\nimport app.model.Color;\n\n"
            "public class J {\n  void f() { render(); }\n}\n"
        ),
    })

    assert _call_targets(tmp_path, "use/A.scala::A.go") == {"render", "helper"}
    assert _call_targets(tmp_path, "client/J.java::J.f") == {"render"}


_MEMBERS = """\
package app.model

class Validator {
  def validate(n: Int): Int = n
  def log(m: String): Unit = ()
}

case class Page(n: Int)

trait Logging {
  def info(m: String): Unit = ()
}

object Fixtures {
  def fixture(n: Int): Int = n
}
"""


def _bare_calls(root: Path, imports: str, declaration: str, *calls: str) -> set[str]:
    """What the calls in ``Svc.go`` are stored as, beside the types of ``_MEMBERS``."""
    body = "\n".join(f"    {call}" for call in calls)
    _build(root, {
        "model/Members.scala": _MEMBERS,
        "model/Top.scala": "package app.model\n\ndef helper(n: Int): Int = n\n",
        "svc/Svc.scala": (
            f"package app.svc\n\n{imports}\n\n"
            "class Base {\n  def inherited(n: Int): Int = n\n}\n\n"
            f"{declaration} {{\n  def go(): Unit = {{\n{body}\n  }}\n"
            "  def own(n: Int): Int = n\n}\n\n"
            "object Svc {\n  def made(n: Int): Int = n\n}\n"
        ),
    })
    return _call_targets(root, "svc/Svc.scala::Svc.go")


def test_a_call_without_a_receiver_is_not_a_call_to_a_method_of_an_imported_class(tmp_path):
    assert _bare_calls(
        tmp_path, "import app.model.{Validator, Page, Logging}",
        "class Svc extends ExternalBase", "validate(1)", 'log("x")',
    ) == {"validate", "log"}


def test_a_call_in_a_class_body_is_not_a_call_to_a_method_of_an_imported_class(tmp_path):
    _build(tmp_path, {
        "model/Members.scala": _MEMBERS,
        "svc/Svc.scala": (
            "package app.svc\n\nimport app.model.Validator\n\n"
            "class Svc extends ExternalBase {\n  val checked = validate(1)\n}\n"
        ),
    })

    assert _call_targets(tmp_path, "svc/Svc.scala::Svc.checked") == {"validate"}


def test_importing_a_package_wholesale_puts_no_method_of_its_classes_in_scope(tmp_path):
    assert _bare_calls(
        tmp_path, "import app.model.*", "class Svc", "validate(1)", "fixture(2)",
    ) == {"validate", "fixture"}


@pytest.mark.parametrize("statement", [
    "import app.model.Fixtures.*",
    "import app.model.Fixtures._",
    "import app.model.Fixtures.fixture",
    "import app.model.Fixtures.{fixture}",
])
def test_a_call_without_a_receiver_is_a_call_to_a_member_the_file_imports(
    tmp_path, statement,
):
    assert _bare_calls(tmp_path, statement, "class Svc", "fixture(1)") == {
        "model/Members.scala::Fixtures.fixture",
    }


def test_importing_one_member_leaves_the_other_members_out_of_scope(tmp_path):
    assert _bare_calls(
        tmp_path, "import app.model.Validator.log", "class Svc", "validate(1)",
    ) == {"validate"}


@pytest.mark.parametrize("call", ["Page(1)", "new Page(1)"])
def test_constructing_an_imported_class_is_a_call_to_that_class(tmp_path, call):
    assert _bare_calls(tmp_path, "import app.model.Page", "class Svc", call) == {
        "model/Members.scala::Page",
    }


def test_a_call_without_a_receiver_is_a_call_to_an_imported_top_level_definition(tmp_path):
    assert _bare_calls(tmp_path, "import app.model.helper", "class Svc", "helper(1)") == {
        "model/Top.scala::helper",
    }


@pytest.mark.parametrize("declaration, call, target", [
    ("class Svc", "own(1)", "svc/Svc.scala::Svc.own"),
    ("class Svc", "made(1)", "svc/Svc.scala::Svc.made"),
    ("class Svc extends Base", "inherited(1)", "svc/Svc.scala::Base.inherited"),
    (
        "class Svc extends Base with Logging with ExternalBase", 'info("x")',
        "model/Members.scala::Logging.info",
    ),
    ("class Svc extends Validator", "validate(1)", "model/Members.scala::Validator.validate"),
])
def test_a_call_without_a_receiver_is_a_call_to_a_member_of_its_own_class_or_an_ancestor(
    tmp_path, declaration, call, target,
):
    assert _bare_calls(
        tmp_path, "import app.model.{Validator, Logging}", declaration, call,
    ) == {target}


@pytest.mark.parametrize("statement", [
    "import app.model.Color.RED", "import app.model.Color.*",
])
def test_importing_the_members_of_a_type_is_evidence_for_its_file_alone(tmp_path, statement):
    _build(tmp_path, {
        **_REPO,
        "use/Cases.scala": f"package app.use\n\n{statement}\n\nclass Cases\n",
    })

    store, _ = _get_store(repo_root=str(tmp_path))
    try:
        imported_files, _, _ = store._import_evidence()
    finally:
        store.close()

    assert imported_files[_absolute(tmp_path, "use/Cases.scala")] == {
        "app.model.Color." + statement.rpartition(".")[2],
        _absolute(tmp_path, "model/Shapes.scala"),
    }


_COLOR = "package app.model\n\nclass Color\n"
_COLOR_USERS = {
    "model/Neighbour.scala": "package app.model\n\nclass Neighbour(val c: Color)\n",
    "use/Plain.scala": (
        "package app.use\n\nimport app.model.Color\n\nclass Plain(val c: Color)\n"
    ),
    "use/Wild.scala": "package app.use\n\nimport app.model.*\n\nclass Wild(val c: Color)\n",
}
_ALL_COLOR_USERS = {
    "model/Neighbour.scala::Neighbour", "use/Plain.scala::Plain", "use/Wild.scala::Wild",
}
_COLOR_IMPORTERS = {"use/Plain.scala": None, "use/Wild.scala": "app.model"}


def test_a_type_added_after_its_users_were_parsed_is_referenced_by_them(tmp_path):
    _build_committed(tmp_path, _COLOR_USERS)

    _update(tmp_path, {"model/Color.scala": _COLOR})

    assert _referrers(tmp_path, "model/Color.scala::Color") == _ALL_COLOR_USERS
    assert _importers(tmp_path, "model/Color.scala::Color") == _COLOR_IMPORTERS


def test_a_type_renamed_away_and_back_keeps_its_references(tmp_path):
    _build_committed(tmp_path, {"model/Color.scala": _COLOR, **_COLOR_USERS})

    _update(tmp_path, {"model/Color.scala": "package app.model\n\nclass Colour\n"})

    assert _referrers(tmp_path, "model/Color.scala::Colour") == set()
    assert {target for _, target in _stored_references(tmp_path)} == {
        "Color", "app.model.Color",
    }

    _update(tmp_path, {"model/Color.scala": _COLOR})

    assert _referrers(tmp_path, "model/Color.scala::Color") == _ALL_COLOR_USERS
    assert _importers(tmp_path, "model/Color.scala::Color") == _COLOR_IMPORTERS


def test_a_type_whose_file_is_removed_and_added_again_keeps_its_references(tmp_path):
    _build_committed(tmp_path, {"model/Color.scala": _COLOR, **_COLOR_USERS})

    _update(tmp_path, {"model/Color.scala": None})

    assert {target for _, target in _stored_references(tmp_path)} == {
        "Color", "app.model.Color",
    }
    assert {source for source, _ in _stored_references(tmp_path)} == _ALL_COLOR_USERS

    _update(tmp_path, {"model/Color.scala": _COLOR})

    assert _referrers(tmp_path, "model/Color.scala::Color") == _ALL_COLOR_USERS
    assert _importers(tmp_path, "model/Color.scala::Color") == _COLOR_IMPORTERS


def test_a_type_whose_file_the_store_removes_keeps_its_references_once_read_again(tmp_path):
    _build_committed(tmp_path, {"model/Color.scala": _COLOR, **_COLOR_USERS})
    store, _ = _get_store(repo_root=str(tmp_path))
    try:
        assert store.remove_files_permanently([_absolute(tmp_path, "model/Color.scala")]) == 1
    finally:
        store.close()

    _update(tmp_path, {"model/Color.scala": _COLOR + "\nclass Tint\n"})

    assert _referrers(tmp_path, "model/Color.scala::Color") == _ALL_COLOR_USERS


def test_a_type_whose_file_moves_within_its_package_keeps_its_references(tmp_path):
    _build_committed(tmp_path, {"model/Color.scala": _COLOR, **_COLOR_USERS})

    _update(tmp_path, {"model/Color.scala": None, "paint/Color.scala": _COLOR})

    assert _referrers(tmp_path, "paint/Color.scala::Color") == _ALL_COLOR_USERS
    assert _importers(tmp_path, "paint/Color.scala::Color") == _COLOR_IMPORTERS

    _update(tmp_path, {"paint/Color.scala": None, "model/Color.scala": _COLOR})

    assert _referrers(tmp_path, "model/Color.scala::Color") == _ALL_COLOR_USERS


def test_a_type_removed_while_a_user_is_edited_is_referenced_again_once_it_returns(tmp_path):
    _build_committed(tmp_path, {"model/Color.scala": _COLOR, **_COLOR_USERS})

    _update(tmp_path, {
        "model/Color.scala": None,
        "model/Neighbour.scala": (
            "package app.model\n\nclass Neighbour(val c: Color, val n: Int)\n"
        ),
    })
    _update(tmp_path, {"model/Color.scala": _COLOR})

    assert _referrers(tmp_path, "model/Color.scala::Color") == _ALL_COLOR_USERS


@pytest.mark.parametrize("moved_to, removed", [
    ("model/Color.scala", None),
    ("other/Color.scala", "model/Color.scala"),
])
def test_a_type_moved_to_another_package_is_referenced_only_through_the_new_one(
    tmp_path, moved_to, removed,
):
    _build_committed(tmp_path, {"model/Color.scala": _COLOR, **_COLOR_USERS})
    moved = {moved_to: "package app.other\n\nclass Color\n"}
    if removed:
        moved[removed] = None

    _update(tmp_path, moved)

    assert _referrers(tmp_path, f"{moved_to}::Color") == set()
    assert _importers(tmp_path, f"{moved_to}::Color") == {}

    _update(tmp_path, {
        "use/Plain.scala": (
            "package app.use\n\nimport app.other.Color\n\nclass Plain(val c: Color)\n"
        ),
    })

    assert _referrers(tmp_path, f"{moved_to}::Color") == {"use/Plain.scala::Plain"}
    assert _importers(tmp_path, f"{moved_to}::Color") == {"use/Plain.scala": None}


def test_a_user_that_drops_its_use_stops_referencing_the_type(tmp_path):
    _build_committed(tmp_path, {"model/Color.scala": _COLOR, **_COLOR_USERS})

    _update(tmp_path, {
        "use/Plain.scala": "package app.use\n\nimport app.model.Color\n\nclass Plain\n",
    })

    assert _referrers(tmp_path, "model/Color.scala::Color") == (
        _ALL_COLOR_USERS - {"use/Plain.scala::Plain"}
    )
    assert _importers(tmp_path, "model/Color.scala::Color") == _COLOR_IMPORTERS


def test_editing_the_file_of_a_type_keeps_the_references_of_other_files(tmp_path):
    _build_committed(tmp_path, {"model/Color.scala": _COLOR, **_COLOR_USERS})

    _update(tmp_path, {"model/Color.scala": _COLOR + "\nclass Extra(val c: Color)\n"})

    assert _referrers(tmp_path, "model/Color.scala::Color") == (
        _ALL_COLOR_USERS | {"model/Color.scala::Extra"}
    )
    assert _importers(tmp_path, "model/Color.scala::Color") == _COLOR_IMPORTERS


def test_a_second_candidate_added_later_unbinds_the_use_it_makes_ambiguous(tmp_path):
    _build_committed(tmp_path, {
        "model/Color.scala": _COLOR,
        "use/Both.scala": (
            "package app.use\n\nimport app.model.*\nimport app.other.*\n\n"
            "class Both(val c: Color)\n"
        ),
    })
    assert _referrers(tmp_path, "model/Color.scala::Color") == {"use/Both.scala::Both"}

    _update(tmp_path, {"other/Color.scala": "package app.other\n\nclass Color\n"})

    assert _referrers(tmp_path, "model/Color.scala::Color") == set()
    assert _referrers(tmp_path, "other/Color.scala::Color") == set()

    _update(tmp_path, {"other/Color.scala": None})

    assert _referrers(tmp_path, "model/Color.scala::Color") == {"use/Both.scala::Both"}


def test_a_graph_built_before_packages_were_recorded_is_reread_by_the_next_update(tmp_path):
    _build_committed(tmp_path, {"model/Color.scala": _COLOR, **_COLOR_USERS})
    store, _ = _get_store(repo_root=str(tmp_path))
    try:
        store._conn.execute(
            "UPDATE nodes SET extra = json_remove(extra, '$.scala_packages') "
            "WHERE kind = 'File'",
        )
        store._conn.execute("DELETE FROM edges WHERE kind = 'REFERENCES'")
        store._conn.execute(
            "DELETE FROM metadata WHERE key = 'scala_package_identity_version'",
        )
        store._conn.commit()
    finally:
        store.close()
    assert _referrers(tmp_path, "model/Color.scala::Color") == set()

    _update(tmp_path, {})

    assert _referrers(tmp_path, "model/Color.scala::Color") == _ALL_COLOR_USERS
    assert _importers(tmp_path, "model/Color.scala::Color") == _COLOR_IMPORTERS


def test_a_renamed_import_leaves_the_original_name_to_the_other_rules(tmp_path):
    _build(tmp_path, {
        "model/Color.scala": _COLOR,
        "use/Color.scala": "package app.use\n\nclass Color\n",
        "use/U.scala": (
            "package app.use\n\nimport app.model.{Color as Paint}\n\n"
            "class U {\n  def f(c: Color): Unit = ()\n  def g(p: Paint): Unit = ()\n}\n"
        ),
    })

    assert _referrers(tmp_path, "use/Color.scala::Color") == {"use/U.scala::U.f"}
    assert _referrers(tmp_path, "model/Color.scala::Color") == {"use/U.scala::U.g"}


def test_a_type_named_like_a_built_in_is_referenced_by_package(tmp_path):
    _build(tmp_path, {
        "model/Product.scala": "package app.model\n\ncase class Product(id: Int)\n",
        "model/Cart.scala": (
            "package app.model\n\nclass Cart {\n  def add(p: Product): Unit = ()\n}\n"
        ),
        "use/W.scala": "package app.use\n\nimport app.model.*\n\nclass W(val p: Product)\n",
        "use/E.scala": (
            "package app.use\n\nimport app.model.Product\n\nclass E(val p: Product)\n"
        ),
    })

    assert _referrers(tmp_path, "model/Product.scala::Product") == {
        "model/Cart.scala::Cart.add", "use/W.scala::W", "use/E.scala::E",
    }


def test_a_built_in_type_leaves_no_edge_behind(tmp_path):
    _build(tmp_path, {
        "use/Painter.scala": (
            "package app.use\n\n"
            "class Painter {\n  def paint(s: String): Option[Int] = None\n}\n"
        ),
    })

    assert _stored_references(tmp_path) == set()


def test_a_chained_package_clause_sees_the_types_of_the_outer_package(tmp_path):
    _build(tmp_path, {
        "app/Base.scala": "package app\n\nclass Base\n",
        "app/use/Chained.scala": "package app\npackage use\n\nclass Chained(val b: Base)\n",
        "app/use/Single.scala": "package app.use\n\nclass Single(val b: Base)\n",
    })

    assert _referrers(tmp_path, "app/Base.scala::Base") == {"app/use/Chained.scala::Chained"}


def test_the_nearer_package_of_a_chain_hides_the_outer_one(tmp_path):
    _build(tmp_path, {
        "app/Base.scala": "package app\n\nclass Base\n",
        "app/use/Base.scala": "package app.use\n\nclass Base\n",
        "app/use/Chained.scala": "package app\npackage use\n\nclass Chained(val b: Base)\n",
    })

    assert _referrers(tmp_path, "app/Base.scala::Base") == set()
    assert _referrers(tmp_path, "app/use/Base.scala::Base") == {
        "app/use/Chained.scala::Chained",
    }


def test_a_wildcard_import_outranks_the_own_package_of_other_files(tmp_path):
    _build(tmp_path, {
        "model/Color.scala": _COLOR,
        "use/Color.scala": "package app.use\n\nclass Color\n",
        "use/U.scala": "package app.use\n\nimport app.model.*\n\nclass U(val c: Color)\n",
        "use/V.scala": "package app.use\n\nclass V(val c: Color)\n",
    })

    assert _referrers(tmp_path, "model/Color.scala::Color") == {"use/U.scala::U"}
    assert _referrers(tmp_path, "use/Color.scala::Color") == {"use/V.scala::V"}


def test_an_unbound_use_of_a_type_is_no_route_to_a_type_of_that_name(tmp_path):
    _build(tmp_path, {
        "other/Shapes.scala": _OTHER_SHAPES,
        "use/Unknown.scala": "package app.use\n\nclass Unknown(val c: Color)\n",
    })

    result = query_graph(
        "path_to", _absolute(tmp_path, "use/Unknown.scala::Unknown"),
        repo_root=str(tmp_path), to=_absolute(tmp_path, "other/Shapes.scala::Color"),
    )

    assert result["status"] == "ok", result
    assert result["results"] == []
