"""Scala calls written without parentheses count as calls.

``def ensureConfigured: Task[Unit]`` is called as ``api.ensureConfigured``. That parses
as a member access, so it used to leave no CALLS edge and ``callers_of`` came back
empty. A member access is a call only when the receiver's declared type has a ``def``
of that name with no parameter list.

From dutch3883/code-review-graph#1.
"""

import subprocess
from pathlib import Path

import pytest

from code_review_graph.graph import GraphStore
from code_review_graph.incremental import get_db_path
from code_review_graph.parser import CodeParser, EdgeInfo
from code_review_graph.refactor import rename_preview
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


@pytest.mark.parametrize(("service", "read_of_its_own_val"), [
    ("class S { def run(api: Api) = api.ensureConfigured }", []),
    (
        "class S { val api: Api = make(); def run = api.ensureConfigured }",
        [("S.run", "S.scala::S.api")],
    ),
    ("class S { def run = { val api: Api = make(); api.ensureConfigured } }", []),
    ("class S(x: Int)(implicit api: Api) { def run = api.ensureConfigured }", []),
])
def test_method_parameters_and_typed_vals_give_the_receiver_type(
    tmp_path, service, read_of_its_own_val,
):
    _build(tmp_path, {"app/Api.scala": _API, "app/S.scala": "package app\n" + service})

    assert _parenless_edges(tmp_path) == [
        ("S.run", "Api.scala::Api.ensureConfigured"), *read_of_its_own_val,
    ]


@pytest.mark.parametrize("service", [
    "class S { def run = { val api = make(); api.ensureConfigured } }",
    "class S(api: Api) { def run = { val api = make(); api.ensureConfigured } }",
    "class S(a: Holder) { def run = a.api.ensureConfigured }",
    "class S { def run(f: Int) = make().ensureConfigured }",
])
def test_a_receiver_of_unknown_type_is_no_call(tmp_path, service):
    _build(tmp_path, {"app/Api.scala": _API, "app/S.scala": "package app\n" + service})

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

    assert sorted(str(edge.extra.get("call_syntax")) for edge in calls) == ["None", "parenless"]


@pytest.mark.parametrize("body", [
    "def run(api: Api, xs: List[Int]) = xs.map(api => api.ensureConfigured)",
    "def run(api: Api) = make().map((api: Other) => api.ensureConfigured)",
    "def run(api: Api) = make().map { case (api, n) => api.ensureConfigured }",
    "def run(api: Api) = x match { case Some(api) => api.ensureConfigured }",
    "def run(api: Api) = x match { case api: Other => api.ensureConfigured }",
    "def run(api: Api) = for { api <- find(1) } yield api.ensureConfigured",
    "def run(api: Api) = for { x <- xs; api = x } yield api.ensureConfigured",
    "def run(api: Api) = { val (api, n) = make(); api.ensureConfigured }",
    "def run(api: Api) = { val api, other = make(); api.ensureConfigured }",
])
def test_an_inner_name_hides_the_outer_typed_name(tmp_path, body):
    _build(tmp_path, {
        "app/Api.scala": _API,
        "app/S.scala": "package app\n" f"class S {{ {body} }}",
    })

    assert _parenless_edges(tmp_path) == []


@pytest.mark.parametrize("body", [
    "def run = for { x <- api.ensureConfigured; api <- find(x) } yield api",
    "def run = { make().map(api => api); api.ensureConfigured }",
    "def run = make().map { case (a, b) => api.ensureConfigured }",
])
def test_an_inner_name_hides_nothing_outside_its_scope(tmp_path, body):
    _build(tmp_path, {
        "app/Api.scala": _API, "app/S.scala": "package app\n" f"class S(api: Api) {{ {body} }}",
    })

    assert _parenless_edges(tmp_path) == [("S.run", "Api.scala::Api.ensureConfigured")]


def test_an_enclosing_local_wins_over_a_field_in_a_nested_def(tmp_path):
    _build(tmp_path, {
        "app/Api.scala": _API,
        "app/S.scala": "package app\n" """\
class S(api: Api) {
  def run = {
    val api: Other = make()
    def inner = api.ensureConfigured
    inner
  }
}
""",
    })

    assert _parenless_edges(tmp_path) == []


def _build_unresolved(root: Path) -> None:
    (root / ".git").mkdir()
    user = "class User { def id(x: Int): Int = x }"
    (root / "User.scala").write_text(user, encoding="utf-8")
    test = "class ReportTest { def test_print(user: User) = user.id }"
    (root / "ReportTest.scala").write_text(test, encoding="utf-8")
    built = build_or_update_graph(
        full_rebuild=True, repo_root=str(root), postprocess="none",
    )
    assert built["status"] == "ok"
    assert ("ReportTest.test_print", "id") in _parenless_edges(root)


def test_an_unproven_read_is_no_caller_before_postprocessing(tmp_path):
    _build_unresolved(tmp_path)

    assert _callers(tmp_path, "User.scala", "User.id") == set()
    target = f"{(tmp_path.resolve() / 'User.scala').as_posix()}::User.id"
    assert query_graph("tests_for", target, repo_root=str(tmp_path))["results"] == []


def test_an_unproven_read_is_not_renamed_before_postprocessing(tmp_path):
    _build_unresolved(tmp_path)

    with GraphStore(get_db_path(tmp_path)) as store:
        preview = rename_preview(store, "id", "key")

    assert [Path(edit["file"]).name for edit in preview["edits"]] == ["User.scala"]


def test_an_unproven_read_is_no_route_before_postprocessing(tmp_path):
    (tmp_path / ".git").mkdir()
    (tmp_path / "Report.scala").write_text(
        "class User { def id(x: Int): Int = x }\nclass Report { def show(u: User) = u.id }",
        encoding="utf-8",
    )
    built = build_or_update_graph(
        full_rebuild=True, repo_root=str(tmp_path), postprocess="none",
    )
    assert built["status"] == "ok"
    assert _parenless_edges(tmp_path) == [("Report.show", "id")]

    report = (tmp_path.resolve() / "Report.scala").as_posix()
    result = query_graph(
        "path_to", f"{report}::Report.show", repo_root=str(tmp_path), to=f"{report}::User.id",
    )

    assert result["status"] == "ok", result
    # The declared type of ``u`` is a route to ``User``; the read is not one.
    kinds = [step["kind"] for step in result["results"]]
    assert kinds == ["REFERENCES", "CONTAINS"]
    assert "CALLS" not in kinds


@pytest.mark.parametrize("line", [
    "cache.fetch(1).flatMap(other.fetch)",
    "other.fetch.flatMap(cache.fetch(1))",
])
def test_a_read_and_a_call_on_one_line_are_both_stored(tmp_path, line):
    _build(tmp_path, {
        "app/Cache.scala": "trait Cache { def fetch: Int }",
        "app/S.scala": f"class S(cache: Cache, other: Cache) {{ def load = {line} }}",
    })

    with GraphStore(get_db_path(tmp_path)) as store:
        stored = [
            edge.extra.get("call_syntax") for edge in store.get_all_edges()
            if edge.kind == "CALLS" and edge.target_qualified.endswith("fetch")
        ]
    assert sorted(map(str, stored)) == ["None", "parenless"]


def test_two_reads_of_one_name_on_one_line_keep_their_own_types(tmp_path):
    _build(tmp_path, {
        "app/A.scala": "trait A { def run: Int }",
        "app/B.scala": "trait B { def run: Int }",
        "app/S.scala": "class S(a: A, b: B) { def go = a.run + b.run }",
    })

    assert _parenless_edges(tmp_path) == [
        ("S.go", "A.scala::A.run"), ("S.go", "B.scala::B.run"),
    ]


def test_two_scopes_on_one_line_do_not_share_a_type(tmp_path):
    _build(tmp_path, {
        "app/A.scala": "trait A { def run: Int }",
        "app/B.scala": "trait B { def run: Int }",
        "app/S.scala": "class S { def f(x: A) = x.run; def g(x: B) = x.run }",
    })

    assert _parenless_edges(tmp_path) == [
        ("S.f", "A.scala::A.run"), ("S.g", "B.scala::B.run"),
    ]


def test_only_a_scala_def_answers_a_scala_read(tmp_path):
    _build(tmp_path, {
        "app/api.rb": "class Api\n  def ping\n  end\nend\n",
        "app/S.scala": "class S(api: Api) { def go = api.ping }",
    })

    assert _parenless_edges(tmp_path) == []


def test_known_limit_an_inherited_def_is_not_bound(tmp_path):
    """Scala imports resolve to no file, so the parent of a type is unknown."""
    _build(tmp_path, {
        "app/Api.scala": _API,
        "app/ApiLive.scala": "import app.Api\nclass ApiLive extends Api",
        "app/S.scala": "package app\n" "class S(api: ApiLive) { def run = api.ensureConfigured }",
    })

    assert _parenless_edges(tmp_path) == []


_INITIALIZERS_WITH_A_LOCAL = [
    "{{\n    val api: {type} = make()\n    1\n  }}",
    "if (ready) {{\n    val api: {type} = make()\n    1\n  }} else 2",
    "if (ready)\n    val api: {type} = make()\n    api\n  else make()",
    "xs.map((x: Int) => {{\n    val api: {type} = make()\n    x\n  }})",
    "x match {{ case 1 => val api: {type} = make(); 1 }}",
]


@pytest.mark.parametrize("initializer", _INITIALIZERS_WITH_A_LOCAL)
def test_a_local_in_a_field_initializer_is_no_field(tmp_path, initializer):
    local = initializer.format(type="Api")
    _build(tmp_path, {
        "app/Api.scala": _API,
        "app/S.scala": "package app\n" f"""\
class S extends Base {{
  val h = {local}
  def run = api.ensureConfigured
}}
""",
    })

    assert _parenless_edges(tmp_path) == []


@pytest.mark.parametrize("initializer", _INITIALIZERS_WITH_A_LOCAL)
def test_a_local_in_a_field_initializer_hides_no_field(tmp_path, initializer):
    local = initializer.format(type="Other")
    _build(tmp_path, {
        "app/Api.scala": _API,
        "app/S.scala": "package app\n" f"""\
class S(api: Api) {{
  val h = {local}
  def run = api.ensureConfigured
}}
""",
    })

    assert _parenless_edges(tmp_path) == [("S.run", "Api.scala::Api.ensureConfigured")]


@pytest.mark.parametrize("local", ["def api = make()", "object api"])
def test_a_local_def_or_object_hides_the_outer_typed_name(tmp_path, local):
    _build(tmp_path, {
        "app/Api.scala": _API,
        "app/S.scala": "package app\n" f"""\
class S(api: Api) {{
  def run = {{
    {local}
    api.ensureConfigured
  }}
}}
""",
    })

    assert _parenless_edges(tmp_path) == []


@pytest.mark.parametrize("declared", [
    "Api*", "(Api, Int)", "Api => Unit", "=> Api", "Optional[Api]", "Type[Api]",
])
def test_a_type_that_only_mentions_the_class_gives_no_type(tmp_path, declared):
    _build(tmp_path, {
        "app/Api.scala": _API,
        "app/S.scala": (
            "package app\n"
            f"class S {{ def run(api: {declared}) = api.ensureConfigured }}"
        ),
    })

    assert _parenless_edges(tmp_path) == []


@pytest.mark.parametrize("declared", ["Api[F]", "app.Api", "app.Api[F]"])
def test_an_applied_or_qualified_type_binds(tmp_path, declared):
    _build(tmp_path, {
        "app/Api.scala": _API,
        "app/S.scala": (
            "package app\n"
            f"class S {{ def run(api: {declared}) = api.ensureConfigured }}"
        ),
    })

    assert _parenless_edges(tmp_path) == [("S.run", "Api.scala::Api.ensureConfigured")]


def test_the_same_read_twice_on_one_line_is_two_edges(tmp_path):
    _build(tmp_path, {
        "app/A.scala": "trait A { def run: Int }",
        "app/S.scala": "class S(a: A) { def go = a.run + a.run }",
    })

    assert _parenless_edges(tmp_path) == [("S.go", "A.scala::A.run")] * 2


def test_a_generic_receiver_type_binds_to_its_class(tmp_path):
    _build(tmp_path, {
        "app/Service.scala": "trait Service[F] { def ping: F }",
        "app/S.scala": "class S[F](api: Service[F]) { def run = api.ping }",
    })

    assert _parenless_edges(tmp_path) == [("S.run", "Service.scala::Service.ping")]


def test_a_read_in_a_test_is_coverage_only_when_bound(tmp_path):
    _build(tmp_path, {
        "app/Api.scala": _API,
        "app/User.scala": "case class User(id: Int)",
        "app/ApiTest.scala": "package app\n" """\
class ApiTest(api: Api, user: User) {
  def test_configured = api.ensureConfigured
  def test_id = user.id
}
""",
    })

    with GraphStore(get_db_path(tmp_path)) as store:
        assert [
            (
                edge.source_qualified.rsplit("/", 1)[-1],
                edge.target_qualified.rsplit("::", 1)[-1],
            )
            for edge in store.get_all_edges()
            if edge.kind == "TESTED_BY" and edge.extra.get("call_syntax") == "parenless"
        ] == [("Api.scala::Api.ensureConfigured", "ApiTest.test_configured")]


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=root, check=True, capture_output=True,
    )


def _build_then_change(root: Path, files: dict[str, str], changed: str, text: str) -> None:
    for rel, content in files.items():
        (root / rel).write_text(content, encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "init")
    assert build_or_update_graph(full_rebuild=True, repo_root=str(root))["status"] == "ok"
    if "def ensureConfigured" in files["Api.scala"]:
        assert _parenless_edges(root) == [
            ("Service.connect", "Api.scala::Api.ensureConfigured"),
        ]
    (root / changed).write_text(text, encoding="utf-8")
    assert build_or_update_graph(repo_root=str(root), base="HEAD")["status"] == "ok"


@pytest.mark.parametrize("changed_def", [
    "trait Api { def ensureConfigured(force: Boolean): Task[Unit] }",
    "trait Api",
])
def test_an_update_of_the_declaring_file_alone_drops_the_edge(tmp_path, changed_def):
    _build_then_change(
        tmp_path, {"Api.scala": _API, "Service.scala": _SERVICE}, "Api.scala", changed_def,
    )

    assert _parenless_edges(tmp_path) == []


def test_a_def_added_later_is_read_by_a_caller_the_update_did_not_touch(tmp_path):
    _build_then_change(
        tmp_path, {"Api.scala": "trait Api", "Service.scala": _SERVICE}, "Api.scala", _API,
    )

    assert _parenless_edges(tmp_path) == [("Service.connect", "Api.scala::Api.ensureConfigured")]


def _sample_calls(edges) -> list[tuple[str, str, int, dict]]:
    return sorted(
        (
            (
                edge[0].rsplit("::", 1)[-1].rsplit("/", 1)[-1],
                edge[1].rsplit("::", 1)[-1],
                edge[2],
                edge[3],
            )
            for edge in edges
            if edge[3].get("call_syntax") != "parenless"
        ),
        key=lambda row: (row[0], row[2], row[1]),
    )


_REPO_RECEIVER = {
    "receiver": "repo",
    "receiver_type": "Repository",
    "receiver_resolution": "typed_receiver",
}

_UNTYPED_RECEIVER = {"receiver": "users", "receiver_binding": "unknown"}
_SAMPLE_CALLS = [
    ("InMemoryRepo.findById", "get", 18, _UNTYPED_RECEIVER),
    ("InMemoryRepo.save", "put", 21, _UNTYPED_RECEIVER),
    ("InMemoryRepo.save", "println", 22, {}),
    ("InMemoryRepo.users", "HashMap", 15, {"receiver": "mutable"}),
    ("UserService.apply", "UserService", 34, {}),
    ("UserService.createUser", "User", 26, {}),
    ("UserService.createUser", "Repository.save", 27, _REPO_RECEIVER),
    ("UserService.getUser", "Repository.findById", 31, _REPO_RECEIVER),
]


def _ambiguous_apply(root: Path) -> dict:
    sample = root.resolve() / "sample.scala"
    target = f"{sample.as_posix()}::UserService"
    nodes, _ = CodeParser().parse_file(sample)
    _, companion = [n for n in nodes if n.name == "UserService" and n.kind == "Class"]
    return {
        "ambiguous_targets": [target, f"{target}:S{GraphStore._semantic_disambiguator(companion)}"],
        "ambiguous_target_count": 2,
        "ambiguous_targets_truncated": False,
        "collision_endpoint": target,
        "confidence": 0.4,
        "confidence_tier": "AMBIGUOUS",
    }


def test_parenthesised_calls_are_extracted_as_before(tmp_path):
    fixture = Path(__file__).parent / "fixtures" / "sample.scala"
    _, edges = CodeParser().parse_file(fixture)
    parsed = _sample_calls(
        (e.source, e.target, e.line, e.extra) for e in edges if e.kind == "CALLS"
    )
    _build(tmp_path, {"sample.scala": fixture.read_text(encoding="utf-8")})
    with GraphStore(get_db_path(tmp_path)) as store:
        stored = _sample_calls(
            (e.source_qualified, e.target_qualified, e.line, e.extra)
            for e in store.get_all_edges() if e.kind == "CALLS"
        )

    assert parsed == _SAMPLE_CALLS
    assert stored == [
        (source, target, line, _ambiguous_apply(tmp_path) if line == 34 else extra)
        for source, target, line, extra in _SAMPLE_CALLS
    ]


@pytest.mark.parametrize("parameter", ["_", "_: Other"])
def test_a_wildcard_parameter_binds_no_name(tmp_path, parameter):
    _build(tmp_path, {
        "app/Api.scala": _API,
        "app/S.scala": "package app\n" f"""\
class S(api: Api) {{
  def run = xs.map(({parameter}) => api.ensureConfigured)
}}
""",
    })

    assert _parenless_edges(tmp_path) == [("S.run", "Api.scala::Api.ensureConfigured")]
