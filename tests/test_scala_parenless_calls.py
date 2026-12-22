"""Scala calls written without parentheses count as calls.

``def ensureConfigured: Task[Unit]`` is called as ``api.ensureConfigured``. That parses
as a member access, so it used to leave no CALLS edge and ``callers_of`` came back
empty. A member access is a call only when the receiver's declared type has a ``def``
of that name with no parameter list.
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


def _parenless_edges(root: Path) -> list[tuple[str, str]]:
    with GraphStore(get_db_path(root)) as store:
        return sorted(
            (
                edge.source_qualified.rsplit("::", 1)[-1],
                edge.target_qualified.rsplit("/", 1)[-1],
            )
            for edge in store.get_all_edges()
            if edge.kind == "CALLS" and edge.extra.get("call_syntax") == "parenless"
        )


def test_member_access_on_a_declared_receiver_is_a_call():
    calls = _calls_named(_parse(_SERVICE), "ensureConfigured")

    assert [edge.source.rsplit("::", 1)[-1] for edge in calls] == ["Service.connect"]
    assert calls[0].extra["call_syntax"] == "parenless"
    assert calls[0].extra["receiver_type"] == "Api"


def test_a_call_with_arguments_keeps_one_edge():
    calls = _parse("""\
class Main(api: Api) {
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


def test_callers_of_a_parameterless_def_declared_in_another_file(tmp_path):
    _build(tmp_path, {"app/Api.scala": _API, "app/Service.scala": _SERVICE})

    assert _callers(tmp_path, "app/Api.scala", "Api.ensureConfigured") == {"Service.connect"}
    assert _parenless_edges(tmp_path) == [
        ("Service.connect", "Api.scala::Api.ensureConfigured"),
    ]


@pytest.mark.parametrize("service", [
    "class S { def run(api: Api) = api.ensureConfigured }",
    "class S { val api: Api = make(); def run = api.ensureConfigured }",
    "class S { def run = { val api: Api = make(); api.ensureConfigured } }",
    "class S(x: Int)(implicit api: Api) { def run = api.ensureConfigured }",
])
def test_method_parameters_and_typed_vals_give_the_receiver_type(tmp_path, service):
    _build(tmp_path, {"app/Api.scala": _API, "app/S.scala": service})

    assert _parenless_edges(tmp_path) == [("S.run", "Api.scala::Api.ensureConfigured")]


@pytest.mark.parametrize("service", [
    "class S { def run = { val api = make(); api.ensureConfigured } }",
    "class S(api: Api) { def run = { val api = make(); api.ensureConfigured } }",
    "class S(a: Holder) { def run = a.api.ensureConfigured }",
    "class S { def run(f: Int) = make().ensureConfigured }",
])
def test_a_receiver_of_unknown_type_is_no_call(tmp_path, service):
    _build(tmp_path, {"app/Api.scala": _API, "app/S.scala": service})

    assert _parenless_edges(tmp_path) == []


def test_a_field_read_never_means_another_types_def(tmp_path):
    _build(tmp_path, {
        "app/User.scala": "case class User(id: Int)",
        "app/Other.scala": "trait Other { def id: Int }",
        "app/Report.scala": "class Report { def print(user: User) = user.id }",
    })

    with GraphStore(get_db_path(tmp_path)) as store:
        assert [
            edge for edge in store.get_all_edges()
            if edge.kind == "CALLS" and edge.target_qualified.endswith("id")
        ] == []


def test_a_def_with_a_parameter_list_is_no_parenless_call(tmp_path):
    _build(tmp_path, {
        "app/User.scala": "class User { def id(x: Int): Int = x; def key(): Int = 1 }",
        "app/Report.scala": "class Report { def print(user: User) = user.id + user.key }",
    })

    assert _parenless_edges(tmp_path) == []


def test_the_receiver_type_picks_between_same_named_defs(tmp_path):
    _build(tmp_path, {
        "app/A.scala": "trait A { def run: Int }",
        "app/B.scala": "trait B { def run: Int }",
        "app/S.scala": "class S(a: A) { def go = a.run }",
    })

    assert _parenless_edges(tmp_path) == [("S.go", "A.scala::A.run")]


def test_an_own_method_is_not_bound_to_a_same_file_namesake(tmp_path):
    _build(tmp_path, {
        "app/S.scala": "class S(user: User) { def role = user.role }",
    })

    assert _parenless_edges(tmp_path) == []


def test_field_reads_are_dropped_after_the_build(tmp_path):
    _build(tmp_path, {
        "app/Api.scala": _API,
        "app/Service.scala": _SERVICE,
        "app/View.scala": "class View(user: User) { def title = user.name }",
    })

    with GraphStore(get_db_path(tmp_path)) as store:
        assert [
            edge.target_qualified.rsplit("::", 1)[-1]
            for edge in store.get_all_edges()
            if edge.kind == "CALLS" and edge.extra.get("call_syntax") == "parenless"
        ] == ["Api.ensureConfigured"]


def test_a_read_stored_without_a_receiver_type_is_dropped(tmp_path):
    _build(tmp_path, {"app/Api.scala": _API, "app/Service.scala": _SERVICE})

    with GraphStore(get_db_path(tmp_path)) as store:
        service = (tmp_path.resolve() / "app/Service.scala").as_posix()
        store.upsert_edge(EdgeInfo(
            kind="CALLS", source=f"{service}::Service.connect", target="ensureConfigured",
            file_path=service, line=1, extra={"call_syntax": "parenless"},
        ))
        store.commit()
        store.resolve_bare_call_targets()

        assert [
            edge.target_qualified
            for edge in store.get_all_edges()
            if edge.kind == "CALLS" and edge.line == 1
        ] == []


@pytest.mark.parametrize("line", [
    "cache.fetch(1).flatMap(other.fetch)",
    "other.fetch.flatMap(cache.fetch(1))",
])
def test_a_field_read_does_not_replace_a_call_on_the_same_line(line):
    calls = _calls_named(
        _parse(f"class Service(cache: Cache, other: Cache) {{ def load = {line} }}"), "fetch",
    )

    assert [edge.extra.get("call_syntax") for edge in calls] == [None]


def test_parenthesised_calls_are_extracted_as_before():
    fixture = Path(__file__).parent / "fixtures" / "sample.scala"
    _, edges = CodeParser().parse_file(fixture)

    assert sorted(
        (edge.source.rsplit("::", 1)[-1], edge.target.rsplit("::", 1)[-1], edge.line)
        for edge in edges
        if edge.kind == "CALLS" and edge.extra.get("call_syntax") != "parenless"
    ) == [
        (fixture.as_posix(), "HashMap", 15),
        ("InMemoryRepo.findById", "get", 18),
        ("InMemoryRepo.save", "println", 22),
        ("InMemoryRepo.save", "put", 21),
        ("UserService.apply", "UserService", 34),
        ("UserService.createUser", "Repository.save", 27),
        ("UserService.createUser", "User", 26),
        ("UserService.getUser", "Repository.findById", 31),
    ]
