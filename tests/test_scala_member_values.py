"""A Scala member ``val``, ``lazy val``, ``implicit val`` or ``given`` is a node of its owner.

``object Registry { val entries = ... }`` used to leave no node, so ``callers_of
Registry.entries`` answered ``not_found`` however often the value was read. A member
value is now a ``Function`` node with no parameter list, marked ``scala_kind``, and a
read of it binds on the same evidence as a read of a parameterless ``def``. A local
value, a class parameter and a pattern value stay out of the graph.

From dutch3883/code-review-graph#7.
"""

from pathlib import Path

import pytest

from code_review_graph.flows import detect_entry_points
from code_review_graph.graph import GraphStore
from code_review_graph.incremental import get_db_path
from code_review_graph.refactor import find_dead_code
from code_review_graph.tools.query import query_graph
from tests.test_scala_member_reads import (
    _build,
    _build_committed,
    _callers,
    _member_reads,
    _update,
)

_REGISTRY = """\
package app.core

object Registry {
  val entries: List[String] = List("a")
}
"""

_READS_ON_THE_OBJECT = """\
package app.main

import app.core.Registry

object Main {
  def asArgument = consume(Registry.entries)
  def inExpression = extra ++ Registry.entries
  def alone = Registry.entries
}
"""

_ALL_READS = [
    ("Main.alone", "Registry.scala::Registry.entries"),
    ("Main.asArgument", "Registry.scala::Registry.entries"),
    ("Main.inExpression", "Registry.scala::Registry.entries"),
]


def _functions(root: Path) -> dict[str, tuple[str | None, str | None]]:
    """Function node -> (its parent, its ``scala_kind``)."""
    with GraphStore(get_db_path(root)) as store:
        return {
            node.qualified_name.rsplit("::", 1)[-1]: (
                node.parent_name, node.extra.get("scala_kind"),
            )
            for node in store.get_nodes_by_kind(["Function"])
        }


_MEMBER_VALUES = """\
  val plain: Int = 1
  lazy val deferred = compute()
  implicit val ambient: Ordering[Int] = makeOrdering
  given ordering: Ordering[String] = makeOrdering
"""


@pytest.mark.parametrize("owner", ["object", "class", "trait"])
def test_a_member_val_is_a_node_of_its_owner(tmp_path, owner):
    _build(tmp_path, {
        "core/Box.scala": f"package app.core\n\n{owner} Box {{\n{_MEMBER_VALUES}}}\n",
    })

    assert _functions(tmp_path) == {
        "Box.plain": ("Box", "val"),
        "Box.deferred": ("Box", "lazy_val"),
        "Box.ambient": ("Box", "val"),
        "Box.ordering": ("Box", "given"),
    }


def test_a_member_val_of_an_enum_is_a_node_of_the_enum(tmp_path):
    _build(tmp_path, {
        "core/Shade.scala": "package app.core\n\nenum Shade {\n  case Dark\n  val depth = 1\n}\n",
    })

    assert _functions(tmp_path) == {"Shade.depth": ("Shade", "val")}


def test_a_local_val_is_no_node(tmp_path):
    _build(tmp_path, {
        "core/Box.scala": """\
package app.core

object Box {
  def inBody = {
    val first = 1
    first
  }
  val outer = {
    val second = 2
    second
  }
  def inLambda = items.map { item =>
    val third = item
    third
  }
  def inCase = items match {
    case head =>
      val fourth = head
      fourth
  }
}
""",
    })

    assert set(_functions(tmp_path)) == {"Box.inBody", "Box.outer", "Box.inLambda", "Box.inCase"}


def test_a_class_parameter_is_no_node(tmp_path):
    _build(tmp_path, {
        "core/User.scala": (
            "package app.core\n\ncase class User(id: Int)\n\n"
            "class Holder(val kept: Int) {\n  def twice = kept * 2\n}\n"
        ),
    })

    assert set(_functions(tmp_path)) == {"Holder.twice"}


def test_a_pattern_val_is_no_node(tmp_path):
    _build(tmp_path, {
        "core/Box.scala": """\
package app.core

object Box {
  val (left, right) = split()
  val first, second = 0
  val Some(inner) = find()
}
""",
    })

    assert _functions(tmp_path) == {}


def test_a_read_on_the_named_object_is_a_use_of_its_val(tmp_path):
    _build(tmp_path, {
        "core/Registry.scala": _REGISTRY,
        "main/Main.scala": _READS_ON_THE_OBJECT,
    })

    assert _callers(tmp_path, "core/Registry.scala", "Registry.entries") == {
        "Main.asArgument", "Main.inExpression", "Main.alone",
    }


def test_a_same_named_val_of_another_object_is_not_used(tmp_path):
    _build(tmp_path, {
        "core/Registry.scala": _REGISTRY,
        "core/Other.scala": "package app.core\n\nobject Other {\n  val entries = List(\"b\")\n}\n",
        "main/Main.scala": (
            "package app.main\n\nimport app.core.Other\n\n"
            "object Main { def run = consume(Other.entries) }\n"
        ),
    })

    assert _member_reads(tmp_path) == [("Main.run", "Other.scala::Other.entries")]


def test_a_bare_read_in_the_same_owner_is_a_use(tmp_path):
    _build(tmp_path, {
        "core/Other.scala": "package app.core\n\nobject Other {\n  val layer = make()\n}\n",
        "core/Wiring.scala": (
            "package app.core\n\nobject Wiring {\n"
            "  val layer = make()\n"
            "  lazy val live = layer ++ Other.layer\n}\n"
        ),
    })

    assert _member_reads(tmp_path) == [
        ("Wiring.live", "Other.scala::Other.layer"),
        ("Wiring.live", "Wiring.scala::Wiring.layer"),
    ]


@pytest.mark.parametrize("hiding_member", [
    "def withParameter(entries: List[String]) = consume(entries)",
    "def withLocal = {\n    val entries = List(\"x\")\n    consume(entries)\n  }",
    "def withLambda = names.map(entries => consume(entries))",
    "def withPattern = names match { case entries => consume(entries) }",
])
def test_a_parameter_or_local_of_the_same_name_hides_the_val(tmp_path, hiding_member):
    _build(tmp_path, {
        "core/Registry.scala": (
            "package app.core\n\nobject Registry {\n"
            "  val entries: List[String] = List(\"a\")\n"
            f"  {hiding_member}\n}}\n"
        ),
    })

    assert _member_reads(tmp_path) == []


def test_importers_of_a_member_val_are_the_files_importing_it(tmp_path):
    _build(tmp_path, {
        "core/Registry.scala": _REGISTRY,
        "main/Main.scala": (
            "package app.main\n\nimport app.core.Registry.entries\n\n"
            "object Main { def run = consume(entries) }\n"
        ),
        "main/Unrelated.scala": "package app.main\n\nobject Unrelated\n",
    })

    root = tmp_path.resolve().as_posix()
    result = query_graph(
        "importers_of", f"{root}/core/Registry.scala::Registry.entries", repo_root=str(tmp_path),
    )

    assert result["status"] == "ok", result
    assert {
        row["importer"].removeprefix(f"{root}/") for row in result["results"]
    } == {"main/Main.scala"}


def test_a_call_in_a_val_initializer_is_made_by_the_val(tmp_path):
    _build(tmp_path, {
        "core/Factory.scala": (
            "package app.core\n\nobject Factory {\n"
            "  def make(size: Int): Int = size\n"
            "  val built = make(1)\n}\n"
        ),
    })

    assert _callers(tmp_path, "core/Factory.scala", "Factory.make") == {"Factory.built"}


def test_a_val_added_or_removed_later_changes_the_answer_on_update(tmp_path):
    _build_committed(tmp_path, {
        "core/Registry.scala": _REGISTRY, "main/Main.scala": _READS_ON_THE_OBJECT,
    })
    assert _member_reads(tmp_path) == _ALL_READS

    _update(tmp_path, {"core/Registry.scala": "package app.core\n\nobject Registry\n"})
    assert _member_reads(tmp_path) == []
    assert _functions(tmp_path).get("Registry.entries") is None

    _update(tmp_path, {
        "core/Registry.scala": _REGISTRY, "main/Main.scala": _READS_ON_THE_OBJECT + "\n",
    })
    assert _member_reads(tmp_path) == _ALL_READS


@pytest.mark.parametrize("written_by", ["1", "2", "3", "4"])
def test_a_graph_built_before_vals_were_nodes_is_reread_by_the_next_update(tmp_path, written_by):
    _build_committed(tmp_path, {
        "core/Registry.scala": _REGISTRY, "main/Main.scala": _READS_ON_THE_OBJECT,
    })
    with GraphStore(get_db_path(tmp_path)) as store:
        store._conn.execute(
            "DELETE FROM edges WHERE target_qualified LIKE '%::Registry.entries'",
        )
        store._conn.execute("DELETE FROM nodes WHERE name = 'entries'")
        store._conn.execute(
            "UPDATE metadata SET value = ? WHERE key = 'scala_package_identity_version'",
            (written_by,),
        )
        store._conn.commit()
    assert "Registry.entries" not in _functions(tmp_path)

    _update(tmp_path, {})

    assert _functions(tmp_path)["Registry.entries"] == ("Registry", "val")
    assert _member_reads(tmp_path) == _ALL_READS


def test_a_val_nobody_reads_is_no_dead_code_and_no_flow_entry(tmp_path):
    _build(tmp_path, {
        "core/Box.scala": (
            f"package app.core\n\nobject Box {{\n{_MEMBER_VALUES}"
            "  def unusedDef(size: Int) = size\n}\n"
        ),
    })

    with GraphStore(get_db_path(tmp_path)) as store:
        dead = {row["name"] for row in find_dead_code(store, kind="Function")}
        entries = {node.name for node in detect_entry_points(store)}

    assert dead == {"unusedDef"}
    assert entries == {"unusedDef"}


def test_only_scala_gets_value_nodes(tmp_path):
    _build(tmp_path, {
        "kotlin/Box.kt": "package app\n\nobject Box {\n    val layer = 1\n}\n",
        "golang/box.go": "package box\n\nvar Layer = 1\n",
        "web/box.ts": "export const layer = 1;\n",
    })

    assert _functions(tmp_path) == {}


def test_a_typed_member_val_still_types_calls_on_it(tmp_path):
    _build(tmp_path, {
        "core/Api.scala": "package app.core\n\nclass Api {\n  def run(): Int = 1\n}\n",
        "core/Service.scala": (
            "package app.core\n\nclass Service {\n"
            "  val api: Api = new Api\n"
            "  def go = api.run()\n}\n"
        ),
    })

    assert _callers(tmp_path, "core/Api.scala", "Api.run") == {"Service.go"}
    assert _callers(tmp_path, "core/Service.scala", "Service.api") == {"Service.go"}


def test_a_read_of_a_case_class_parameter_stays_unbound(tmp_path):
    _build(tmp_path, {
        "core/User.scala": "package app.core\n\ncase class User(id: Int)\n",
        "core/Show.scala": (
            "package app.core\n\nobject Show {\n  def show(user: User) = consume(user.id)\n}\n"
        ),
    })

    assert _member_reads(tmp_path) == []


def test_tests_for_says_how_many_tests_are_direct_and_how_many_indirect(tmp_path):
    _build(tmp_path, {
        "app.py": "def helper():\n    return 1\n\n\ndef run():\n    return helper()\n",
        "tests/test_app.py": (
            "from app import helper\n\n\ndef test_helper():\n    assert helper() == 1\n"
        ),
    })
    root = tmp_path.resolve().as_posix()

    indirect = query_graph("tests_for", f"{root}/app.py::run", repo_root=str(tmp_path))
    direct = query_graph("tests_for", f"{root}/app.py::helper", repo_root=str(tmp_path))

    assert [row["indirect"] for row in indirect["results"]] == [True]
    assert indirect["summary"].endswith(": 0 direct, 1 indirect (tests of something it calls)")
    assert [row["indirect"] for row in direct["results"]] == [False]
    assert "indirect" not in direct["summary"]
