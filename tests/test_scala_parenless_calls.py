"""Scala calls written without parentheses count as calls.

``def ensureConfigured: Task[Unit]`` is called as ``api.ensureConfigured``. That parses
as a member access, so it used to leave no CALLS edge and ``callers_of`` came back
empty. A member access counts only when it can mean a ``def`` with no parameter list.
"""

from pathlib import Path

import pytest

from code_review_graph.graph import GraphStore
from code_review_graph.incremental import get_db_path
from code_review_graph.parser import CodeParser, EdgeInfo
from code_review_graph.tools.build import build_or_update_graph
from code_review_graph.tools.query import query_graph

_API = """\
package app

trait Api {
  def ensureConfigured: Task[Unit]
}
"""

_SERVICE = """\
package app

class Service(api: Api) {
  def connect: Task[Unit] =
    for {
      _ <- api.ensureConfigured
    } yield ()
}
"""


def _parse(source: str) -> list[EdgeInfo]:
    _, edges = CodeParser().parse_bytes(Path("/repo/Main.scala"), source.encode())
    return [edge for edge in edges if edge.kind == "CALLS"]


def _calls_named(edges: list[EdgeInfo], name: str) -> list[EdgeInfo]:
    return [edge for edge in edges if edge.target.rsplit(".", 1)[-1].endswith(name)]


def _build(root: Path, files: dict[str, str]) -> None:
    (root / ".git").mkdir()
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    assert build_or_update_graph(full_rebuild=True, repo_root=str(root))["status"] == "ok"


def _callers(root: Path, relative: str, symbol: str) -> set[str]:
    target = f"{(root.resolve() / relative).as_posix()}::{symbol}"
    result = query_graph("callers_of", target, repo_root=str(root))
    assert result["status"] == "ok", result
    return {row["qualified_name"].rsplit("::", 1)[-1] for row in result["results"]}


def _parenless_edges(store: GraphStore) -> list[str]:
    return [
        edge.target_qualified.rsplit("::", 1)[-1]
        for edge in store.get_all_edges()
        if edge.kind == "CALLS" and edge.extra.get("call_syntax") == "parenless"
    ]


def test_member_access_in_a_for_comprehension_is_a_call():
    calls = _calls_named(_parse(_SERVICE), "ensureConfigured")

    assert [edge.source.rsplit("::", 1)[-1] for edge in calls] == ["Service.connect"]
    assert calls[0].extra["call_syntax"] == "parenless"


def test_a_call_with_arguments_keeps_one_edge():
    calls = _parse("""\
object Main {
  def run = {
    api.doConnect(1)
    api.foo[Int](1)
    api.enabled = true
    api.ensureConfigured.map(identity)
  }
}
""")

    assert sorted(edge.target for edge in calls) == [
        "doConnect", "ensureConfigured", "foo", "map",
    ]
    assert {
        edge.target for edge in calls if edge.extra.get("call_syntax") == "parenless"
    } == {"ensureConfigured"}


@pytest.mark.parametrize("expression", [
    "api.client.ensureConfigured", "api.ensureConfigured.orDie",
])
def test_a_chained_member_access_is_still_a_call(expression):
    calls = _calls_named(_parse(f"object Main {{ def run = {expression} }}"), "ensureConfigured")

    assert [edge.extra["call_syntax"] for edge in calls] == ["parenless"]


def test_member_access_never_means_a_val_or_a_def_with_parameters(tmp_path):
    _build(tmp_path, {
        "app/User.scala": """\
package app

class User {
  val name: String = "n"
  def id(x: Int): Int = x
  def show(other: User) = other.id
}
""",
        "app/Row.scala": """\
package app

class Row {
  def id: Int = 1
}
""",
        "app/Report.scala": """\
package app

import app.User

class Report {
  def print(user: User) = user.id + user.name.length
}
""",
    })

    assert _callers(tmp_path, "app/User.scala", "User.id") == set()
    assert _callers(tmp_path, "app/Row.scala", "Row.id") == {"User.show", "Report.print"}


def test_callers_of_a_parameterless_def_declared_in_another_file(tmp_path):
    _build(tmp_path, {"app/Api.scala": _API, "app/Service.scala": _SERVICE})

    assert _callers(tmp_path, "app/Api.scala", "Api.ensureConfigured") == {"Service.connect"}


def test_field_reads_are_dropped_after_the_build(tmp_path):
    _build(tmp_path, {
        "app/Api.scala": _API,
        "app/Service.scala": _SERVICE,
        "app/View.scala": """\
package app

class View(user: User) {
  def title = user.name
}
""",
    })

    with GraphStore(get_db_path(tmp_path)) as store:
        assert _parenless_edges(store) == ["ensureConfigured"]


@pytest.mark.parametrize("line", [
    "cache.fetch(1).flatMap(other.fetch)",
    "other.fetch.flatMap(cache.fetch(1))",
])
def test_a_field_read_does_not_replace_a_call_on_the_same_line(tmp_path, line):
    _build(tmp_path, {
        "app/Service.scala": f"""\
package app

class Service(cache: Cache, other: Cache) {{
  def load = {line}
}}
""",
    })

    with GraphStore(get_db_path(tmp_path)) as store:
        assert [
            edge.extra.get("call_syntax")
            for edge in store.get_all_edges()
            if edge.kind == "CALLS" and edge.target_qualified == "fetch"
        ] == [None]
