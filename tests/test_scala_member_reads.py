"""A Scala member read without parentheses is a use of the member it names.

``Registry.entries`` on a named object, and a bare ``entries`` that a member import or
the enclosing owner puts in scope, used to leave no edge, so ``callers_of
Registry.entries`` answered 0 for a ``def entries`` with no parameter list. A read
binds only on evidence: the object the file's package and imports resolve, a member
import, or the reader's own owner. A name alone binds nothing.

From dutch3883/code-review-graph#7.
"""

import subprocess
from pathlib import Path

import pytest

from code_review_graph.graph import GraphStore
from code_review_graph.incremental import get_db_path
from code_review_graph.tools.build import build_or_update_graph
from code_review_graph.tools.query import query_graph

_REGISTRY = """\
package app.core

object Registry {
  def entries: List[String] = List("a")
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


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _build(root: Path, files: dict[str, str]) -> None:
    (root / ".git").mkdir()
    _write(root, files)
    assert build_or_update_graph(full_rebuild=True, repo_root=str(root))["status"] == "ok"


def _callers(root: Path, relative: str, symbol: str) -> set[str]:
    target = f"{(root.resolve() / relative).as_posix()}::{symbol}"
    result = query_graph("callers_of", target, repo_root=str(root))
    assert result["status"] == "ok", result
    return {row["qualified_name"].rsplit("::", 1)[-1] for row in result["results"]}


def _member_reads(root: Path) -> list[tuple[str, str]]:
    with GraphStore(get_db_path(root)) as store:
        return sorted(
            (
                edge.source_qualified.rsplit("::", 1)[-1],
                edge.target_qualified.rsplit("/", 1)[-1],
            )
            for edge in store.get_all_edges()
            if edge.kind == "CALLS" and edge.extra.get("call_syntax") == "parenless"
        )


def test_a_read_on_the_named_object_is_a_use_of_its_parameterless_def(tmp_path):
    _build(tmp_path, {
        "core/Registry.scala": _REGISTRY,
        "main/Main.scala": _READS_ON_THE_OBJECT,
    })

    assert _callers(tmp_path, "core/Registry.scala", "Registry.entries") == {
        "Main.asArgument", "Main.inExpression", "Main.alone",
    }


def test_a_read_on_an_object_of_the_same_package_needs_no_import(tmp_path):
    _build(tmp_path, {
        "core/Registry.scala": _REGISTRY,
        "core/Main.scala": "package app.core\n\nobject Main { def run = Registry.entries }\n",
    })

    assert _member_reads(tmp_path) == [("Main.run", "Registry.scala::Registry.entries")]


def test_a_read_on_a_companion_object_is_a_use_of_its_member(tmp_path):
    _build(tmp_path, {
        "core/Registry.scala": (
            "package app.core\n\ncase class Registry(id: Int) {\n"
            "  def own = Registry.entries\n}\n\n"
            "object Registry {\n  def entries: List[String] = Nil\n}\n"
        ),
        "main/Main.scala": (
            "package app.main\n\nimport app.core.*\n\n"
            "object Main { def run = Registry.entries }\n"
        ),
    })

    assert _callers(tmp_path, "core/Registry.scala", "Registry.entries") == {
        "Registry.own", "Main.run",
    }


def test_a_same_named_member_of_another_object_is_not_used(tmp_path):
    _build(tmp_path, {
        "core/Registry.scala": _REGISTRY,
        "core/Other.scala": (
            "package app.core\n\nobject Other {\n  def entries: List[String] = Nil\n}\n"
        ),
        "main/Main.scala": (
            "package app.main\n\nimport app.core.Other\n\n"
            "object Main { def run = Other.entries }\n"
        ),
    })

    assert _callers(tmp_path, "core/Registry.scala", "Registry.entries") == set()
    assert _callers(tmp_path, "core/Other.scala", "Other.entries") == {"Main.run"}


@pytest.mark.parametrize("imports", ["", "import vendor.lib.Registry\n"])
def test_an_owner_of_the_same_name_the_file_does_not_see_is_not_used(tmp_path, imports):
    _build(tmp_path, {
        "core/Registry.scala": _REGISTRY,
        "main/Main.scala": (
            f"package app.main\n\n{imports}\nobject Main {{ def run = Registry.entries }}\n"
        ),
    })

    assert _member_reads(tmp_path) == []


@pytest.mark.parametrize("member_import", [
    "import app.core.Registry.entries",
    "import app.core.Registry.{entries, other}",
    "import app.core.Registry.*",
    "import app.core.Registry._",
])
def test_a_member_imported_def_read_bare_is_a_use(tmp_path, member_import):
    _build(tmp_path, {
        "core/Registry.scala": _REGISTRY,
        "main/Main.scala": (
            f"package app.main\n\n{member_import}\n\n"
            "object Main {\n  def run = consume(entries)\n}\n"
        ),
    })

    assert _callers(tmp_path, "core/Registry.scala", "Registry.entries") == {"Main.run"}


def test_importing_the_object_alone_puts_no_member_in_scope(tmp_path):
    _build(tmp_path, {
        "core/Registry.scala": _REGISTRY,
        "main/Main.scala": (
            "package app.main\n\nimport app.core.Registry\n\n"
            "object Main {\n  def run = consume(entries)\n}\n"
        ),
    })

    assert _member_reads(tmp_path) == []


def test_a_bare_read_in_the_same_owner_is_a_use(tmp_path):
    _build(tmp_path, {
        "core/Registry.scala": """\
package app.core

object Registry {
  def entries: List[String] = List("a")
  def all = entries ++ List("b")
  def count = entries.size
}
""",
    })

    assert _callers(tmp_path, "core/Registry.scala", "Registry.entries") == {
        "Registry.all", "Registry.count",
    }


@pytest.mark.parametrize("hiding_member", [
    "def withParameter(entries: List[String]) = consume(entries)",
    "def withLocal = {\n    val entries = List(\"x\")\n    consume(entries)\n  }",
    "def withLambda = names.map(entries => consume(entries))",
    "def withPattern = names match { case entries => consume(entries) }",
])
def test_a_parameter_or_local_of_the_same_name_hides_the_member(tmp_path, hiding_member):
    _build(tmp_path, {
        "core/Registry.scala": (
            "package app.core\n\nobject Registry {\n"
            "  def entries: List[String] = List(\"a\")\n"
            f"  {hiding_member}\n}}\n"
        ),
    })

    assert _member_reads(tmp_path) == []


def test_known_limit_an_inherited_bare_read_is_not_bound(tmp_path):
    _build(tmp_path, {
        "core/Base.scala": (
            "package app.core\n\ntrait Base {\n  def entries: List[String] = Nil\n}\n"
        ),
        "core/Child.scala": (
            "package app.core\n\nobject Child extends Base {\n  def all = consume(entries)\n}\n"
        ),
    })

    assert _member_reads(tmp_path) == []


def test_a_member_taking_parameters_is_not_read_without_them(tmp_path):
    _build(tmp_path, {
        "core/Registry.scala": (
            "package app.core\n\nobject Registry {\n"
            "  def entries(limit: Int): List[String] = Nil\n"
            "  def inside = consume(entries)\n}\n"
        ),
        "main/Main.scala": _READS_ON_THE_OBJECT,
    })

    assert _member_reads(tmp_path) == []


def test_a_call_with_arguments_on_the_named_object_stays_one_plain_call(tmp_path):
    _build(tmp_path, {
        "core/Registry.scala": (
            "package app.core\n\nobject Registry {\n"
            "  def entries(limit: Int): List[String] = Nil\n}\n"
        ),
        "main/Main.scala": (
            "package app.main\n\nimport app.core.Registry\n\n"
            "object Main { def run = Registry.entries(1) }\n"
        ),
    })

    assert _member_reads(tmp_path) == []
    assert _callers(tmp_path, "core/Registry.scala", "Registry.entries") == {"Main.run"}


def _commit(root: Path) -> None:
    for args in (["add", "-A"], ["commit", "-qm", "change", "--allow-empty"]):
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
            cwd=root, check=True, capture_output=True,
        )


def _update(root: Path, files: dict[str, str]) -> None:
    _write(root, files)
    assert build_or_update_graph(repo_root=str(root), base="HEAD")["status"] == "ok"
    _commit(root)


_ALL_READS = [
    ("Main.alone", "Registry.scala::Registry.entries"),
    ("Main.asArgument", "Registry.scala::Registry.entries"),
    ("Main.inExpression", "Registry.scala::Registry.entries"),
]


def _build_committed(root: Path, files: dict[str, str]) -> None:
    subprocess.run(["git", "init", "-q"], cwd=root, check=True, capture_output=True)
    _write(root, files)
    _commit(root)
    assert build_or_update_graph(full_rebuild=True, repo_root=str(root))["status"] == "ok"


_WITHOUT_THE_DEF = "package app.core\n\nobject Registry\n"


def test_a_def_removed_then_put_back_changes_the_answer_on_update(tmp_path):
    _build_committed(tmp_path, {
        "core/Registry.scala": _REGISTRY, "main/Main.scala": _READS_ON_THE_OBJECT,
    })
    assert _member_reads(tmp_path) == _ALL_READS

    _update(tmp_path, {"core/Registry.scala": _WITHOUT_THE_DEF})
    assert _member_reads(tmp_path) == []

    _update(tmp_path, {
        "core/Registry.scala": _REGISTRY, "main/Main.scala": _READS_ON_THE_OBJECT + "\n",
    })
    assert _member_reads(tmp_path) == _ALL_READS


def test_known_limit_a_def_added_later_waits_for_the_reader_to_be_reparsed(tmp_path):
    _build_committed(tmp_path, {
        "core/Registry.scala": _WITHOUT_THE_DEF, "main/Main.scala": _READS_ON_THE_OBJECT,
    })

    _update(tmp_path, {"core/Registry.scala": _REGISTRY})

    assert _member_reads(tmp_path) == []
