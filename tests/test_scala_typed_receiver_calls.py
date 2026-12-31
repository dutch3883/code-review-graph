"""A Scala call with arguments binds by the declared type of its receiver.

``client.refresh(c)`` on a ``client: ShoClient`` calls ``ShoClient.refresh``. It used to
be bound by name alone: to the first ``refresh`` in the file, or across files to every
``refresh`` in the repository, so ``callers_of LazClient.refresh`` listed callers whose
receiver is a ``ShoClient``.

From dutch3883/code-review-graph#3.
"""

import subprocess
from pathlib import Path

import pytest

from code_review_graph.graph import GraphStore
from code_review_graph.incremental import _scala_files_writing, get_db_path
from code_review_graph.parser import CodeParser, EdgeInfo
from code_review_graph.tools.build import build_or_update_graph
from code_review_graph.tools.query import query_graph

_LAZ = """\
package app

trait LazClient {
  def refresh(token: String): String
  def fetch[T](token: String): T
}
"""

_SHO = """\
package app

trait ShoClient {
  def refresh(token: String): String
  def fetch[T](token: String): T
}
"""

_SERVICES = """\
package app

class LazService(client: LazClient) {
  def oneLine(c: String): String = client.refresh(c)
  def chained(c: String): String =
    client
      .refresh(c)
  def generic(c: String): String = client.fetch[String](c)
}

class ShoService(client: ShoClient) {
  def oneLine(c: String): String = client.refresh(c)
  def chained(c: String): String =
    client
      .refresh(c)
  def generic(c: String): String = client.fetch[String](c)
}
"""

_ONE_FILE = "\n".join(
    [_LAZ, _SHO.replace("package app\n", ""), _SERVICES.replace("package app\n", "")],
)

_FILE = "/repo/Main.scala"


def _parse(source: str) -> list[EdgeInfo]:
    _, edges = CodeParser().parse_bytes(Path(_FILE), source.encode())
    return [edge for edge in edges if edge.kind == "CALLS"]


def _calls_from(edges: list[EdgeInfo], caller: str, method: str) -> list[EdgeInfo]:
    return [
        edge for edge in edges
        if edge.source.rsplit("::", 1)[-1] == caller
        and edge.target.rsplit("::", 1)[-1].rsplit(".", 1)[-1] == method
    ]


def _call_from(edges: list[EdgeInfo], caller: str, method: str) -> EdgeInfo:
    (edge,) = _calls_from(edges, caller, method)
    return edge


def _build(root: Path, files: dict[str, str]) -> None:
    (root / ".git").mkdir()
    for rel, text in files.items():
        (root / rel).write_text(text, encoding="utf-8")
    assert build_or_update_graph(full_rebuild=True, repo_root=str(root))["status"] == "ok"


def _callers(root: Path, relative: str, symbol: str) -> set[str]:
    target = f"{(root.resolve() / relative).as_posix()}::{symbol}"
    result = query_graph("callers_of", target, repo_root=str(root))
    assert result["status"] == "ok", result
    return {row["qualified_name"].rsplit("::", 1)[-1] for row in result["results"]}


@pytest.mark.parametrize("service, client", [
    ("LazService", "LazClient"),
    ("ShoService", "ShoClient"),
])
@pytest.mark.parametrize("caller, method", [
    ("oneLine", "refresh"),
    ("chained", "refresh"),
    ("generic", "fetch"),
])
def test_same_named_receivers_of_two_classes_bind_to_their_own_types(
    service, client, caller, method,
):
    edge = _call_from(_parse(_ONE_FILE), f"{service}.{caller}", method)

    assert edge.target == f"{_FILE}::{client}.{method}"
    assert edge.extra["receiver_type"] == client


@pytest.mark.parametrize("body", [
    "def run(other: ShoClient, c: String): String = other.refresh(c)",
    """def run(c: String): String = {
    val other: ShoClient = make()
    other.refresh(c)
  }""",
    """def run(c: String): String = {
    var other: ShoClient = make()
    other.refresh(c)
  }""",
])
def test_a_method_parameter_or_a_typed_local_gives_the_receiver_type(body):
    source = f"{_LAZ}\n{_SHO}\nclass Service(client: LazClient) {{\n  {body}\n}}\n"

    assert _call_from(_parse(source), "Service.run", "refresh").target == (
        f"{_FILE}::ShoClient.refresh"
    )


def test_a_type_declared_in_another_file_is_kept_on_the_edge():
    edge = _call_from(_parse(_SERVICES), "ShoService.oneLine", "refresh")

    assert edge.target == "refresh"
    assert edge.extra["receiver_type"] == "ShoClient"
    assert edge.extra["receiver_resolution"] == "typed_receiver_unresolved"


@pytest.mark.parametrize("relative, symbol, service", [
    ("Laz.scala", "LazClient", "LazService"),
    ("Sho.scala", "ShoClient", "ShoService"),
])
@pytest.mark.parametrize("method, callers", [
    ("refresh", {"oneLine", "chained"}),
    ("fetch", {"generic"}),
])
def test_callers_of_a_method_are_only_the_calls_on_its_type(
    tmp_path, relative, symbol, service, method, callers,
):
    _build(tmp_path, {"Laz.scala": _LAZ, "Sho.scala": _SHO, "Services.scala": _SERVICES})

    assert _callers(tmp_path, relative, f"{symbol}.{method}") == {
        f"{service}.{caller}" for caller in callers
    }


@pytest.mark.parametrize("shadowed", [
    'def shadowed(xs: List[Other]): Unit = xs.foreach(client => client.refresh("a"))',
    'def shadowed(x: Other): String = x match { case client => client.refresh("a") }',
    'def shadowed(xs: List[Other]) = for { client <- xs } yield client.refresh("a")',
])
def test_an_inner_name_does_not_take_the_outer_names_type(shadowed):
    edges = _parse(f"""\
package app

class Service(client: ShoClient) {{
  def plain: String = client.refresh("a")
  {shadowed}
}}
""")

    assert _call_from(edges, "Service.plain", "refresh").extra["receiver_type"] == "ShoClient"
    assert "receiver_type" not in _call_from(edges, "Service.shadowed", "refresh").extra


@pytest.mark.parametrize("untyped", [
    """def untyped(c: String): String = {
    val made = make()
    made.refresh(c)
  }""",
    "def untyped(c: String): String = make().refresh(c)",
    "def untyped(c: String): String = client.inner.refresh(c)",
])
def test_a_receiver_without_a_declared_type_stays_a_bare_call(untyped):
    edges = _parse(f"""\
package app

class Service(client: ShoClient) {{
  def typed(c: String): String = client.refresh(c)
  {untyped}
}}
""")

    assert _call_from(edges, "Service.typed", "refresh").extra["receiver_type"] == "ShoClient"
    bare = _call_from(edges, "Service.untyped", "refresh")
    assert bare.target == "refresh"
    assert "receiver_type" not in bare.extra


def test_an_untyped_receiver_is_not_guessed_from_a_same_named_method_in_the_file():
    edges = _parse(f"""\
{_LAZ}
class Service {{
  def untyped(c: String): String = {{
    val made = make()
    made.refresh(c)
  }}
}}
""")

    bare = _call_from(edges, "Service.untyped", "refresh")
    assert bare.target == "refresh"
    assert bare.extra == {"receiver": "made", "receiver_binding": "unknown"}


_PAGE = """\
package app.model

case class Page(items: List[Int]) {
  def map(f: Int => Int): Page = this
}

object Gender {
  def of(code: String): String = code
}
"""

_REPORT = """\
package app.use

import app.model.{Gender, Page}

final case class Message(text: Option[String])

object Report {
  def onField(message: Message) = message.text.map { t => t.trim }
  def onCall(xs: List[Int]) = xs.filter(_ > 0).map(_ + 1)
  def onParens(xs: List[Int]) = (xs ++ xs).map(_ + 1)
  def onBlock(xs: List[Int]) = { xs }.map(_ + 1)
  def onPath() = wrap(Template.Response.of(done = true))
  def typed(p: Page) = p.map(_ + 1)
  def named() = Gender.of("x")
}
"""


@pytest.mark.parametrize("caller, method", [
    ("Report.onField", "map"),
    ("Report.onCall", "map"),
    ("Report.onParens", "map"),
    ("Report.onBlock", "map"),
])
def test_a_call_on_an_unnamed_receiver_is_marked_as_one(caller, method):
    edge = _call_from(_parse(_REPORT), caller, method)

    assert edge.target == method
    assert edge.extra == {"receiver_form": "expression", "receiver_binding": "unknown"}


def test_a_call_on_an_unnamed_receiver_is_not_a_call_to_an_imported_method(tmp_path):
    _build(tmp_path, {"Page.scala": _PAGE, "Report.scala": _REPORT})

    assert _callers(tmp_path, "Page.scala", "Page.map") == {"Report.typed"}
    assert _callers(tmp_path, "Page.scala", "Gender.of") == {"Report.named"}


def test_a_call_on_an_unnamed_receiver_is_not_a_call_to_a_method_of_its_own_file(tmp_path):
    _build(tmp_path, {"Holder.scala": """\
package app

class Holder {
  def update(v: Int): Unit = ()
  def run(): Unit = make().update(2)
}
"""})

    assert _callers(tmp_path, "Holder.scala", "Holder.update") == set()


_EXTRA = """\
package app.other

object Extra {
  def fromString(s: String): String = s
  def update(v: Int): Unit = ()
}
"""


def test_a_call_on_an_object_nested_in_the_file_keeps_its_method_beside_an_imported_one(
    tmp_path,
):
    _build(tmp_path, {"Extra.scala": _EXTRA, "Outer.scala": """\
package app.model

import app.other.Extra

object Outer {
  object Kind {
    def fromString(s: String): Int = 1
  }
  def read(v: String) = Kind.fromString(v)
}
"""})

    assert _callers(tmp_path, "Outer.scala", "Outer.Kind.fromString") == {"Outer.read"}
    assert _callers(tmp_path, "Extra.scala", "Extra.fromString") == set()


def test_a_call_on_an_untyped_value_is_not_a_call_to_a_same_named_method_of_its_file(
    tmp_path,
):
    _build(tmp_path, {"Extra.scala": _EXTRA, "Holder.scala": """\
package app.model

import app.other.Extra

class Holder {
  def update(v: Int): Unit = ()
  def run(): Unit = {
    val ref = make()
    ref.update(1)
  }
}
"""})

    assert _callers(tmp_path, "Holder.scala", "Holder.update") == set()
    assert _callers(tmp_path, "Extra.scala", "Extra.update") == set()


_THINGS = """\
package app.model

object Filter {
  def make(n: Int): Int = n
  def empty: Int = 0
}

object Outer {
  object Inner {
    def create(n: Int): Int = n
  }
}

enum Kind { case A, B }

object Kind {
  def parse(s: String): Int = 1
}

class Page {
  def map(f: Int => Int): Page = this
  def claim(n: Int): Int = n
}
"""

_NAMED = """\
package app.use

import app.model.{{Filter, Kind, Outer}}
{declared}
object Report {{
  def onOther() = Ref.make(1)
  def onOtherPath() = Ref.Inner.make(1)
  def onOtherOuter() = Other.Inner.create(1)
  def onUndeclared() = Cache.empty
  def onUndeclaredCall() = Cache.make(1)
  def onOwner() = Filter.make(1)
  def onPath() = Outer.Inner.create(1)
  def onCompanion() = Kind.parse("a")
}}
"""


def test_a_path_of_type_names_is_the_receiver_whose_last_name_owns_the_member():
    edge = _call_from(_parse(_NAMED.format(declared="")), "Report.onPath", "create")

    assert edge.target == "create"
    assert edge.extra == {
        "receiver": "Outer.Inner",
        "receiver_type": "Outer.Inner",
        "receiver_resolution": "class_receiver",
    }


@pytest.mark.parametrize("declared", ["", "object Ref { }"])
def test_a_call_on_a_named_object_is_a_call_to_a_member_of_that_object_only(
    tmp_path, declared,
):
    _build(tmp_path, {
        "Things.scala": _THINGS, "Report.scala": _NAMED.format(declared=declared),
    })

    assert _callers(tmp_path, "Things.scala", "Filter.make") == {"Report.onOwner"}
    assert _callers(tmp_path, "Things.scala", "Filter.empty") == set()
    assert _callers(tmp_path, "Things.scala", "Outer.Inner.create") == {"Report.onPath"}
    assert _callers(tmp_path, "Things.scala", "Kind.parse") == {"Report.onCompanion"}


_VALUES = """\
package app.use

import app.model.Page

class Calls {
  def claim(n: Int): Int = n
  def onForeign(xs: List[Int]) = xs.map(_ + 1)
  def onLocal() = {
    val made = build()
    made.claim(1)
  }
  def onLambda() = items.foreach(i => i.claim(1))
  def onPattern(x: Any) = x match { case found => found.claim(1) }
  def onTyped(p: Page) = p.claim(1)
  def onSelf() = this.claim(1)
}
"""


@pytest.mark.parametrize("caller, receiver", [
    ("Calls.onForeign", "xs"),
    ("Calls.onLocal", "made"),
    ("Calls.onLambda", "i"),
    ("Calls.onPattern", "found"),
])
def test_a_call_on_a_value_without_a_repository_type_is_marked_as_unknown(caller, receiver):
    (edge,) = [
        edge for edge in _parse(_VALUES)
        if edge.source.endswith(f"::{caller}") and edge.extra.get("receiver") == receiver
    ]

    assert "::" not in edge.target
    assert edge.extra == {"receiver": receiver, "receiver_binding": "unknown"}


def test_a_call_on_a_value_with_a_declared_type_is_not_marked_as_unknown():
    edges = _parse(_VALUES)

    assert "receiver_binding" not in _call_from(edges, "Calls.onTyped", "claim").extra
    assert _call_from(edges, "Calls.onSelf", "claim").target == f"{_FILE}::Calls.claim"


def test_a_call_on_a_value_is_a_call_to_a_method_of_its_declared_type_only(tmp_path):
    _build(tmp_path, {"Things.scala": _THINGS, "Calls.scala": _VALUES})

    assert _callers(tmp_path, "Things.scala", "Page.claim") == {"Calls.onTyped"}
    assert _callers(tmp_path, "Things.scala", "Page.map") == set()
    assert _callers(tmp_path, "Calls.scala", "Calls.claim") == {"Calls.onSelf"}


_KEEPER_TRAIT = """\
package store

trait Keeper {
  def hold[A](key: String, more: String*)(effect: => A): A
  def count(key: String): Int
  def describe(key: String): String = key
  def limit: Int = 1
}
"""

_KEEPER_COMPANION = """\

object Keeper {
  def keyOf(key: String): String = key
  def describe(key: String): String = key
}
"""

_KEEPER = "store/Keeper.scala"
_KEEPER_SPEC = "src/test/scala/store/KeeperSpec.scala"

_KEEPER_CALLS = """\
class KeeperSpec {
  def curried(keeper: Keeper) = keeper.hold("a")(1)
  def typeParameter(keeper: Keeper) = keeper.hold[Int]("a")(1)
  def plain(keeper: Keeper) = keeper.count("a")
  def declaredTwice(keeper: Keeper) = keeper.describe("a")
  def companionOnly(keeper: Keeper) = keeper.keyOf("a")
  def reading(keeper: Keeper): Int = keeper.limit + 1
}
"""

_KEEPER_SUITE = """\
package store

class KeeperSuite {
  val keeper: Keeper = null
  test("holds") { keeper.hold("a")(1) }
}
"""

_KEEPER_SPEC_SOURCE = "package store\n\n" + _KEEPER_CALLS

_VALUE_CALLS = [
    ("KeeperSpec.curried", "Keeper.hold"),
    ("KeeperSpec.typeParameter", "Keeper.hold"),
    ("KeeperSpec.plain", "Keeper.count"),
    ("KeeperSpec.reading", "Keeper.limit"),
]


def _write(root: Path, files: dict[str, str | None]) -> None:
    for rel, text in files.items():
        path = root / rel
        if text is None:
            path.unlink()
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")


def _commit(root: Path) -> None:
    for args in (["add", "-A"], ["commit", "-qm", "change", "--allow-empty"]):
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
            cwd=root, check=True, capture_output=True,
        )


def _build_committed(root: Path, files: dict[str, str | None]) -> None:
    subprocess.run(["git", "init", "-q"], cwd=root, check=True, capture_output=True)
    _write(root, files)
    _commit(root)
    assert build_or_update_graph(full_rebuild=True, repo_root=str(root))["status"] == "ok"


def _update(root: Path, files: dict[str, str | None]) -> dict:
    _write(root, files)
    result = build_or_update_graph(repo_root=str(root), base="HEAD")
    assert result["status"] == "ok"
    _commit(root)
    return result


def _stored_calls(root: Path) -> dict[str, str]:
    """Caller -> the stored target of its one call, relative to the repository."""
    prefix = f"{root.resolve().as_posix()}/"
    with GraphStore(get_db_path(root)) as store:
        return {
            edge.source_qualified.rsplit("::", 1)[-1]: edge.target_qualified.removeprefix(prefix)
            for edge in store.get_all_edges()
            if edge.kind == "CALLS"
        }


def _tests_for(root: Path, relative: str, symbol: str) -> set[str]:
    target = f"{(root.resolve() / relative).as_posix()}::{symbol}"
    result = query_graph("tests_for", target, repo_root=str(root))
    assert result["status"] == "ok", result
    return {row["qualified_name"].rsplit("::", 1)[-1] for row in result["results"]}


@pytest.mark.parametrize("keeper", [
    pytest.param(_KEEPER_TRAIT + _KEEPER_COMPANION, id="companion-after"),
    pytest.param(
        _KEEPER_TRAIT.replace("package store\n", "package store\n" + _KEEPER_COMPANION),
        id="companion-first",
    ),
    pytest.param(_KEEPER_TRAIT, id="no-companion"),
])
def test_a_call_on_a_typed_value_is_stored_as_a_call_to_the_member_of_its_type(
    tmp_path, keeper,
):
    _build_committed(tmp_path, {_KEEPER: keeper, _KEEPER_SPEC: _KEEPER_SPEC_SOURCE})

    stored = _stored_calls(tmp_path)
    for caller, member in _VALUE_CALLS:
        assert stored[caller].startswith(f"{_KEEPER}::{member}"), caller
        assert caller in _callers(tmp_path, _KEEPER, member), caller
        assert caller in _tests_for(tmp_path, _KEEPER, member), caller


def test_a_value_of_a_class_has_no_member_of_the_companion_object(tmp_path):
    _build_committed(tmp_path, {
        _KEEPER: _KEEPER_TRAIT + _KEEPER_COMPANION, _KEEPER_SPEC: _KEEPER_SPEC_SOURCE,
    })

    assert _stored_calls(tmp_path)["KeeperSpec.companionOnly"] == "keyOf"


def _line_of_the_traits(source: str, declaration: str) -> int:
    lines = source.splitlines()
    return lines.index(declaration, lines.index("trait Keeper {")) + 1


@pytest.mark.parametrize("keeper", [
    pytest.param(_KEEPER_TRAIT + _KEEPER_COMPANION, id="companion-last"),
    pytest.param(
        _KEEPER_TRAIT.replace("package store\n", "package store\n" + _KEEPER_COMPANION),
        id="companion-first",
    ),
])
def test_a_name_the_class_and_its_companion_both_declare_is_the_classes_on_a_value(
    tmp_path, keeper,
):
    _build_committed(tmp_path, {_KEEPER: keeper, _KEEPER_SPEC: _KEEPER_SPEC_SOURCE})

    with GraphStore(get_db_path(tmp_path)) as store:
        (call,) = [
            edge for edge in store.get_all_edges()
            if edge.kind == "CALLS" and edge.source_qualified.endswith("KeeperSpec.declaredTwice")
        ]
        called = store.get_node(call.target_qualified)
    assert called is not None, call.target_qualified
    assert called.line_start == _line_of_the_traits(
        keeper, "  def describe(key: String): String = key",
    )

    _update(tmp_path, {_KEEPER: _KEEPER_TRAIT})

    assert _stored_calls(tmp_path)["KeeperSpec.declaredTwice"] == f"{_KEEPER}::Keeper.describe"


def test_a_call_in_the_body_of_a_test_file_is_a_test_of_the_member(tmp_path):
    suite = "src/test/scala/store/KeeperSuite.scala"
    _build_committed(tmp_path, {_KEEPER: _KEEPER_TRAIT + _KEEPER_COMPANION, suite: _KEEPER_SUITE})

    result = query_graph(
        "tests_for", f"{(tmp_path.resolve() / _KEEPER).as_posix()}::Keeper.hold",
        repo_root=str(tmp_path),
    )
    assert [row["file_path"] for row in result["results"]] == [
        (tmp_path.resolve() / suite).as_posix(),
    ]


def test_a_caller_outside_test_code_is_not_a_test_of_the_member(tmp_path):
    _build_committed(tmp_path, {
        _KEEPER: _KEEPER_TRAIT + _KEEPER_COMPANION,
        "store/Calls.scala": _KEEPER_SPEC_SOURCE,
    })

    assert _callers(tmp_path, _KEEPER, "Keeper.count") == {"KeeperSpec.plain"}
    assert _tests_for(tmp_path, _KEEPER, "Keeper.count") == set()


def test_an_override_in_a_subclass_does_not_take_the_call_on_the_declared_type(tmp_path):
    override = "override def hold[A](key: String, more: String*)(effect: => A): A = effect"
    _build_committed(tmp_path, {
        _KEEPER: _KEEPER_TRAIT + _KEEPER_COMPANION,
        "store/DiskKeeper.scala": (
            f"package store\n\nabstract class DiskKeeper extends Keeper {{\n  {override}\n}}\n"
        ),
        "src/test/scala/store/FakeKeeper.scala": (
            f"package store\n\nabstract class FakeKeeper extends Keeper {{\n  {override}\n}}\n"
        ),
        _KEEPER_SPEC: _KEEPER_SPEC_SOURCE,
    })

    assert _stored_calls(tmp_path)["KeeperSpec.curried"] == f"{_KEEPER}::Keeper.hold"
    assert _callers(tmp_path, "store/DiskKeeper.scala", "DiskKeeper.hold") == set()
    assert _callers(
        tmp_path, "src/test/scala/store/FakeKeeper.scala", "FakeKeeper.hold",
    ) == set()


def test_a_same_named_type_in_a_package_the_file_does_not_see_binds_nothing(tmp_path):
    _build_committed(tmp_path, {
        _KEEPER: _KEEPER_TRAIT + _KEEPER_COMPANION,
        _KEEPER_SPEC: "package elsewhere\n\n" + _KEEPER_CALLS,
    })

    stored = _stored_calls(tmp_path)
    assert stored["KeeperSpec.curried"] == "hold"
    assert stored["KeeperSpec.plain"] == "count"
    assert "KeeperSpec.reading" not in stored


@pytest.mark.parametrize("header", [
    pytest.param("package elsewhere\n\nimport store.Keeper\n\n", id="named-import"),
    pytest.param("package elsewhere\n\nimport store._\n\n", id="wildcard-import"),
    pytest.param("package store\npackage inner\n\n", id="enclosing-package"),
])
def test_the_type_of_a_value_is_the_one_its_file_sees(tmp_path, header):
    _build_committed(tmp_path, {
        _KEEPER: _KEEPER_TRAIT + _KEEPER_COMPANION,
        "other/Keeper.scala": _KEEPER_TRAIT.replace("package store", "package other"),
        _KEEPER_SPEC: header + _KEEPER_CALLS,
    })

    stored = _stored_calls(tmp_path)
    for caller, member in _VALUE_CALLS:
        assert stored[caller].startswith(f"{_KEEPER}::{member}"), caller
    assert _callers(tmp_path, "other/Keeper.scala", "Keeper.hold") == set()


def test_adding_or_removing_the_companion_keeps_the_call_on_the_types_member(tmp_path):
    _build_committed(tmp_path, {_KEEPER: _KEEPER_TRAIT, _KEEPER_SPEC: _KEEPER_SPEC_SOURCE})

    for keeper in (_KEEPER_TRAIT + _KEEPER_COMPANION, _KEEPER_TRAIT):
        _update(tmp_path, {_KEEPER: keeper})
        stored = _stored_calls(tmp_path)
        for caller, member in _VALUE_CALLS:
            assert stored[caller].startswith(f"{_KEEPER}::{member}"), caller
        assert "KeeperSpec.curried" in _tests_for(tmp_path, _KEEPER, "Keeper.hold")


def test_a_call_written_before_its_type_appears_binds_when_the_caller_is_updated(tmp_path):
    _build_committed(tmp_path, {_KEEPER: _KEEPER_TRAIT + _KEEPER_COMPANION})

    _update(tmp_path, {_KEEPER_SPEC: _KEEPER_SPEC_SOURCE})

    assert _stored_calls(tmp_path)["KeeperSpec.curried"] == f"{_KEEPER}::Keeper.hold"


_TYPES = """\
package store

object Types {
  trait Inner {
    def go(key: String): String = key
    def cap: Int = 1
  }
}
"""


@pytest.mark.parametrize("header, declared, owner_file, owner, call, read", [
    pytest.param(
        "package elsewhere\n\nimport store.Types\n\n", "Types.Inner",
        "store/Types.scala", "Types.Inner", "go", "cap", id="through-an-imported-object",
    ),
    pytest.param(
        "package elsewhere\n\n", "store.Types.Inner",
        "store/Types.scala", "Types.Inner", "go", "cap", id="full-path-of-a-nested-type",
    ),
    pytest.param(
        "package elsewhere\n\n", "store.Keeper", _KEEPER, "Keeper", "count", "limit",
        id="through-its-package",
    ),
])
def test_a_value_declared_with_a_qualified_type_has_the_members_of_that_type(
    tmp_path, header, declared, owner_file, owner, call, read,
):
    _build_committed(tmp_path, {
        _KEEPER: _KEEPER_TRAIT + _KEEPER_COMPANION,
        "store/Types.scala": _TYPES,
        "elsewhere/Svc.scala": (
            f"{header}class Svc(keeper: {declared}) {{\n"
            f"  def calling = keeper.{call}(\"a\")\n"
            f"  def reading = keeper.{read}\n}}\n"
        ),
    })

    assert _stored_calls(tmp_path)["Svc.calling"] == f"{owner_file}::{owner}.{call}"
    assert _callers(tmp_path, owner_file, f"{owner}.{call}") == {"Svc.calling"}
    assert _callers(tmp_path, owner_file, f"{owner}.{read}") == {"Svc.reading"}


def test_guard_a_qualified_type_the_file_cannot_reach_binds_nothing(tmp_path):
    _build_committed(tmp_path, {
        _KEEPER: _KEEPER_TRAIT,
        "elsewhere/Svc.scala": (
            "package elsewhere\n\nclass Svc(keeper: other.Keeper) {\n"
            "  def calling = keeper.count(\"a\")\n  def reading = keeper.limit\n}\n"
        ),
    })

    assert _stored_calls(tmp_path) == {"Svc.calling": "count"}


_SVC_BODY = """\
class Svc(keeper: {declared}) {{
  def calling = keeper.{call}("a")
  def reading = keeper.{read}
}}
"""


def test_guard_a_path_through_an_object_of_the_callers_own_file_names_the_nested_type(tmp_path):
    _build_committed(tmp_path, {
        "store/Types.scala": _TYPES + "\n" + _SVC_BODY.format(
            declared="Types.Inner", call="go", read="cap",
        ),
    })

    assert _callers(tmp_path, "store/Types.scala", "Types.Inner.go") == {"Svc.calling"}
    assert _callers(tmp_path, "store/Types.scala", "Types.Inner.cap") == {"Svc.reading"}


def test_a_qualified_type_is_not_a_same_named_type_of_the_callers_own_file(tmp_path):
    own = "elsewhere/Svc.scala"
    _build_committed(tmp_path, {
        _KEEPER: _KEEPER_TRAIT,
        own: (
            "package elsewhere\n\ntrait Keeper {\n  def count(key: String): Int = 1\n"
            "  def limit: Int = 1\n}\n\n"
            + _SVC_BODY.format(declared="store.Keeper", call="count", read="limit")
        ),
    })

    for member, caller in (("Keeper.count", "Svc.calling"), ("Keeper.limit", "Svc.reading")):
        assert _callers(tmp_path, _KEEPER, member) == {caller}
        assert _callers(tmp_path, own, member) == set()


@pytest.mark.parametrize("companion_first", [False, True])
def test_a_read_of_a_name_the_class_and_its_companion_both_declare_is_the_classes(
    tmp_path, companion_first,
):
    declared = [
        "trait Keeper {\n  def label: String = \"\"\n}\n",
        "object Keeper {\n  def label: String = \"\"\n}\n",
    ]
    keeper = "package store\n\n" + "\n".join(reversed(declared) if companion_first else declared)
    _build_committed(tmp_path, {
        _KEEPER: keeper,
        "store/Svc.scala": "package store\n\nclass Svc(keeper: Keeper) {\n"
                           "  def reading = keeper.label\n}\n",
    })

    with GraphStore(get_db_path(tmp_path)) as store:
        (read,) = [edge for edge in store.get_all_edges() if edge.kind == "CALLS"]
        member = store.get_node(read.target_qualified)
    assert member is not None, read.target_qualified
    assert member.line_start == _line_of_the_traits(keeper, "  def label: String = \"\"")


def test_a_spec_calling_a_member_of_a_named_object_is_a_test_of_that_member(tmp_path):
    _build_committed(tmp_path, {
        _KEEPER: _KEEPER_TRAIT + _KEEPER_COMPANION,
        _KEEPER_SPEC: (
            "package store\n\nclass KeeperSpec {\n  def named = Keeper.keyOf(\"a\")\n}\n"
        ),
        "store/Main.scala": (
            "package store\n\nobject Main {\n  def run = Keeper.keyOf(\"a\")\n}\n"
        ),
    })

    assert _callers(tmp_path, _KEEPER, "Keeper.keyOf") == {"KeeperSpec.named", "Main.run"}
    assert _tests_for(tmp_path, _KEEPER, "Keeper.keyOf") == {"KeeperSpec.named"}


_KEEPER_READER = """\
package store

class Reader(keeper: Keeper) {
  def reading: Int = keeper.limit
  def calling: Int = keeper.count("a")
}
"""

_KEEPER_READER_SPEC = """\
package store

class ReaderSpec {
  def reading(keeper: Keeper): Int = keeper.limit
}
"""

_KEEPER_RENAMED = _KEEPER_TRAIT.replace("def limit", "def cap")
_READER = "store/Reader.scala"
_READER_SPEC = "src/test/scala/store/ReaderSpec.scala"


def _answers(root: Path) -> dict[tuple[str, str], tuple[str, frozenset[str]]]:
    answers = {}
    for pattern in ("callers_of", "tests_for"):
        for member in ("Keeper.limit", "Keeper.count"):
            result = query_graph(
                pattern, f"{(root.resolve() / _KEEPER).as_posix()}::{member}",
                repo_root=str(root),
            )
            answers[pattern, member] = (result["status"], frozenset(
                row["qualified_name"].rsplit("::", 1)[-1] for row in result.get("results", [])
            ))
    return answers


@pytest.mark.parametrize("first, steps", [
    pytest.param(_KEEPER_TRAIT, [_KEEPER_RENAMED, _KEEPER_TRAIT], id="renamed-away-and-back"),
    pytest.param(_KEEPER_TRAIT, [None, _KEEPER_TRAIT], id="file-deleted-and-restored"),
    pytest.param(_KEEPER_RENAMED, [_KEEPER_TRAIT], id="member-added-later"),
])
def test_a_change_to_the_declaring_file_alone_answers_like_a_full_build(
    tmp_path, first, steps,
):
    readers = {_READER: _KEEPER_READER, _READER_SPEC: _KEEPER_READER_SPEC}
    updated = tmp_path / "updated"
    updated.mkdir()
    _build_committed(updated, {_KEEPER: first, **readers})

    for number, keeper in enumerate(steps):
        _update(updated, {_KEEPER: keeper})

        rebuilt = tmp_path / f"rebuilt{number}"
        rebuilt.mkdir()
        _build_committed(rebuilt, {**({_KEEPER: keeper} if keeper else {}), **readers})
        assert _answers(updated) == _answers(rebuilt), number
    assert _answers(updated)["callers_of", "Keeper.limit"] == (
        "ok", frozenset({"Reader.reading", "ReaderSpec.reading"}),
    )
    assert _answers(updated)["tests_for", "Keeper.limit"] == (
        "ok", frozenset({"ReaderSpec.reading"}),
    )


_PATH_KEEPER = "app/store/Keeper.scala"
_PATH_KEEPER_SOURCE = """\
package app.store

trait Keeper {
  def count(key: String): Int = 1
  def limit: Int = 1
}
"""
_LIMIT_IN_COMPANION = """\
package app.store

trait Keeper {
  def count(key: String): Int = 1
}

object Keeper {
  def limit: Int = 1
}
"""
_LIMIT_IN_A_SIBLING = """\
package app.store

trait Keeper {
  def count(key: String): Int = 1
}

trait Sibling {
  def limit: Int = 1
}
"""
_LIMIT_BESIDE_AN_EMPTY_SIBLING = _PATH_KEEPER_SOURCE + "\ntrait Sibling {\n}\n"
_LIMIT_AS_A_NESTED_CLASS = _PATH_KEEPER_SOURCE.replace("def limit: Int = 1", "class limit")
# Each reader only reads: a file with no edge into the declaring file is one
# the update finds by nothing but the member's name.
_LIMIT_READERS = {
    f"{folder}/{name}.scala":
        f"{header}class {name}(k: {declared}) {{\n  def reading = k.limit\n}}\n"
    for folder, name, header, declared in [
        ("app/store", "Same", "package app.store\n\n", "Keeper"),
        ("app/store/inner", "Child", "package app.store\npackage inner\n\n", "Keeper"),
        ("other", "ByName", "package other\n\nimport app.store.Keeper\n\n", "Keeper"),
        ("other", "Wildcard", "package other\n\nimport app.store._\n\n", "Keeper"),
        ("other", "Renamed", "package other\n\nimport app.store.{Keeper => K}\n\n", "K"),
        ("other", "FullPath", "package other\n\n", "app.store.Keeper"),
        ("app", "FromParent", "package app\n\n", "store.Keeper"),
        ("other", "PackageImport", "package other\n\nimport app.store\n\n", "store.Keeper"),
    ]
}
_LIMIT_READERS["other/Unrelated.scala"] = "package other\n\nclass Unrelated {\n  def run = 1\n}\n"
_READERS_A_FULL_BUILD_BINDS = {
    "Same", "Child", "ByName", "Wildcard", "FullPath", "FromParent", "PackageImport",
}


def _call_edges(root: Path) -> set[tuple[str, str]]:
    prefix = f"{root.resolve().as_posix()}/"
    with GraphStore(get_db_path(root)) as store:
        return {
            (edge.source_qualified.removeprefix(prefix), edge.target_qualified.removeprefix(prefix))
            for edge in store.get_all_edges()
            if edge.kind == "CALLS"
        }


@pytest.mark.parametrize("first, steps", [
    pytest.param(
        _PATH_KEEPER_SOURCE,
        [_PATH_KEEPER_SOURCE.replace("def limit", "def cap"), _PATH_KEEPER_SOURCE],
        id="renamed-away-and-back",
    ),
    pytest.param(
        _PATH_KEEPER_SOURCE,
        [_PATH_KEEPER_SOURCE.replace("def limit", "def limit(scale: Int)"), _PATH_KEEPER_SOURCE],
        id="parameter-added-and-removed",
    ),
    pytest.param(
        _PATH_KEEPER_SOURCE,
        [_PATH_KEEPER_SOURCE.replace("package app.store", "package app.depot"),
         _PATH_KEEPER_SOURCE],
        id="package-moved-and-back",
    ),
    pytest.param(_PATH_KEEPER_SOURCE, [None, _PATH_KEEPER_SOURCE], id="deleted-and-restored"),
    pytest.param(
        _LIMIT_IN_COMPANION, [_PATH_KEEPER_SOURCE, _LIMIT_IN_COMPANION, _PATH_KEEPER_SOURCE],
        id="moved-between-class-and-companion",
    ),
    pytest.param(
        _LIMIT_IN_A_SIBLING, [_LIMIT_BESIDE_AN_EMPTY_SIBLING], id="moved-from-another-trait",
    ),
    pytest.param(
        _LIMIT_AS_A_NESTED_CLASS, [_PATH_KEEPER_SOURCE], id="nested-class-becomes-a-member",
    ),
])
def test_every_step_of_a_change_to_a_member_leaves_the_calls_of_a_full_build(
    tmp_path, first, steps,
):
    updated = tmp_path / "updated"
    updated.mkdir()
    _build_committed(updated, {_PATH_KEEPER: first, **_LIMIT_READERS})

    for number, keeper in enumerate(steps):
        _update(updated, {_PATH_KEEPER: keeper})

        rebuilt = tmp_path / f"rebuilt{number}"
        rebuilt.mkdir()
        _build_committed(
            rebuilt, {**({_PATH_KEEPER: keeper} if keeper else {}), **_LIMIT_READERS},
        )
        assert _call_edges(updated) == _call_edges(rebuilt), number
    assert {
        source.rsplit("::", 1)[-1].removesuffix(".reading")
        for source, target in _call_edges(updated)
        if target == f"{_PATH_KEEPER}::Keeper.limit"
    } == _READERS_A_FULL_BUILD_BINDS


def test_an_update_reads_again_only_the_files_that_write_a_changed_name(tmp_path):
    others = {
        f"app/store/Other{number}.scala":
            f"package app.store\n\nclass Other{number} {{\n  def run{number} = refreshed\n}}\n"
        for number in range(300)
    }
    for number in range(3):
        others[f"app/store/Other{number}.scala"] += "// spare\n"
    _build_committed(tmp_path, {_PATH_KEEPER: _PATH_KEEPER_SOURCE, **others})

    body_only = _PATH_KEEPER_SOURCE.replace("Int = 1\n}", "Int = 2\n}")
    assert body_only != _PATH_KEEPER_SOURCE
    assert _update(tmp_path, {_PATH_KEEPER: body_only})["files_updated"] == 1

    with_fresh = body_only.replace("  def limit", "  def fresh: Int = 3\n  def limit")
    assert _update(tmp_path, {_PATH_KEEPER: with_fresh})["files_updated"] == 1

    with_spare = with_fresh.replace("  def limit", "  def spare: Int = 4\n  def limit")
    assert _update(tmp_path, {_PATH_KEEPER: with_spare})["files_updated"] == 4


_UNREACHABLE_SPEC = (
    "package elsewhere\n\nclass UnreachSpec(keeper: other.Keeper) {\n"
    "  def calling = keeper.count(\"a\")\n}\n"
)
_REACHING_SPEC = (
    "package store\n\nclass ReachSpec(keeper: Keeper) {\n"
    "  def calling = keeper.count(\"a\")\n}\n"
)


def test_a_test_found_by_name_only_is_marked_like_the_same_row_of_callers_of(tmp_path):
    _build_committed(tmp_path, {
        _KEEPER: _KEEPER_TRAIT,
        "src/test/scala/elsewhere/UnreachSpec.scala": _UNREACHABLE_SPEC,
        "src/test/scala/store/ReachSpec.scala": _REACHING_SPEC,
    })
    target = f"{(tmp_path.resolve() / _KEEPER).as_posix()}::Keeper.count"

    marks = {}
    for pattern in ("callers_of", "tests_for"):
        result = query_graph(pattern, target, repo_root=str(tmp_path))
        marks[pattern] = {
            row["qualified_name"].rsplit("::", 1)[-1]: row.get("target_resolution")
            for row in result["results"]
        }
    assert marks["tests_for"] == marks["callers_of"] == {
        "UnreachSpec.calling": "unresolved", "ReachSpec.calling": None,
    }
    assert "1 of them matches by name only and may be wrong" in result["summary"]


@pytest.mark.parametrize("pattern", ["callers_of", "tests_for"])
@pytest.mark.parametrize("resolution, listed", [
    ("direct", {"ReachSpec.calling"}), ("unresolved", {"UnreachSpec.calling"}),
])
def test_a_resolution_filter_keeps_the_same_rows_in_both_patterns(
    tmp_path, pattern, resolution, listed,
):
    _build_committed(tmp_path, {
        _KEEPER: _KEEPER_TRAIT,
        "src/test/scala/elsewhere/UnreachSpec.scala": _UNREACHABLE_SPEC,
        "src/test/scala/store/ReachSpec.scala": _REACHING_SPEC,
    })
    target = f"{(tmp_path.resolve() / _KEEPER).as_posix()}::Keeper.count"

    result = query_graph(pattern, target, repo_root=str(tmp_path), resolution=resolution)

    assert {row["qualified_name"].rsplit("::", 1)[-1] for row in result["results"]} == listed


@pytest.mark.parametrize("pattern", ["callers_of", "tests_for"])
def test_the_count_of_name_only_rows_is_in_the_confidence_of_both_patterns(tmp_path, pattern):
    _build_committed(tmp_path, {
        _KEEPER: _KEEPER_TRAIT,
        "src/test/scala/elsewhere/UnreachSpec.scala": _UNREACHABLE_SPEC,
        "src/test/scala/store/ReachSpec.scala": _REACHING_SPEC,
    })
    target = f"{(tmp_path.resolve() / _KEEPER).as_posix()}::Keeper.count"

    result = query_graph(pattern, target, repo_root=str(tmp_path))

    assert "1 of 2" in result["confidence"]
    assert "by name only and may be wrong" in result["confidence"]


_CONF = """\
package conf

class Conf {
  trait Keeper {
    def count(key: String): Int = 1
    def limit: Int = 1
  }
}
"""


@pytest.mark.parametrize("caller, member", [
    pytest.param(
        "package elsewhere\n\nimport store.{Types => T}\n\n"
        "class Caller(k: T.Inner) {\n  def calling = k.go(\"a\")\n}\n",
        ("store/Types.scala", "Types.Inner.go"), id="renamed-import",
    ),
])
def test_a_call_whose_type_path_the_graph_cannot_place_is_still_found_by_the_types_name(
    tmp_path, caller, member,
):
    _build_committed(tmp_path, {
        "store/Types.scala": _TYPES, "conf/Conf.scala": _CONF, "elsewhere/Caller.scala": caller,
    })

    assert _callers(tmp_path, *member) == {"Caller.calling"}


def test_a_type_path_through_a_value_stays_unbound_and_is_listed_by_name_only(tmp_path):
    _build_committed(tmp_path, {
        "conf/Conf.scala": _CONF,
        "elsewhere/Shadow.scala": (
            "package elsewhere\n\nclass Shadow(cfg: conf.Conf) {\n"
            "  def f(k: cfg.Keeper) = k.count(\"a\")\n}\n"
        ),
    })
    target = f"{(tmp_path.resolve() / 'conf/Conf.scala').as_posix()}::Conf.Keeper.count"

    assert _stored_calls(tmp_path) == {"Shadow.f": "count"}
    result = query_graph("callers_of", target, repo_root=str(tmp_path))
    assert {
        row["qualified_name"].rsplit("::", 1)[-1]: row.get("target_resolution")
        for row in result["results"]
    } == {"Shadow.f": "unresolved"}


_SETTINGS = "package config\n\nclass Settings {\n  def timeout = 1\n}\n"


@pytest.mark.parametrize("svc", [
    pytest.param(
        "class Svc(settings: config.Settings) {\n"
        "  def reading(config: Int) = settings.timeout\n}\n",
        id="method-parameter",
    ),
    pytest.param(
        "class Svc(settings: config.Settings) {\n"
        "  def reading = {\n    val config = 1\n    settings.timeout\n  }\n}\n",
        id="local-value",
    ),
    pytest.param(
        "class Svc(settings: config.Settings) {\n"
        "  def reading: Int => Int = config => settings.timeout\n}\n",
        id="lambda-parameter",
    ),
    pytest.param(
        "class Svc(settings: config.Settings) {\n"
        "  def reading(x: Any) = x match {\n    case config: Int => settings.timeout\n  }\n}\n",
        id="pattern-binding",
    ),
    pytest.param(
        "class Svc(config: config.Settings) {\n  def reading = config.timeout\n}\n",
        id="the-value-itself",
    ),
])
def test_a_value_named_like_the_package_of_a_type_path_leaves_the_type_in_the_package(
    tmp_path, svc,
):
    _build_committed(tmp_path, {
        "config/Settings.scala": _SETTINGS,
        "elsewhere/Svc.scala": f"package elsewhere\n\n{svc}",
    })

    assert _call_edges(tmp_path) == {
        ("elsewhere/Svc.scala::Svc.reading", "config/Settings.scala::Settings.timeout"),
    }


def test_a_value_declared_after_a_type_path_does_not_move_the_type_into_its_own(tmp_path):
    _build_committed(tmp_path, {
        _KEEPER: _KEEPER_TRAIT,
        "conf/Conf.scala": _CONF,
        "elsewhere/Svc.scala": (
            "package elsewhere\n\nclass Svc(k: store.Keeper) {\n"
            "  def reading(store: conf.Conf) = k.limit\n}\n"
        ),
    })

    assert _call_edges(tmp_path) == {
        ("elsewhere/Svc.scala::Svc.reading", "store/Keeper.scala::Keeper.limit"),
    }


@pytest.mark.parametrize("caller", [
    pytest.param(
        "class Caller {\n  def calling(store: store.Keeper) = store.count(\"a\")\n}\n",
        id="named-like-the-package-of-its-own-type",
    ),
    pytest.param(
        "class Caller {\n"
        "  def calling(store: Int, k: store.Keeper) = k.count(\"a\")\n}\n",
        id="beside-a-parameter-named-like-the-package",
    ),
])
def test_a_parameter_type_path_names_the_package_whatever_its_list_declares(tmp_path, caller):
    _build_committed(tmp_path, {
        _KEEPER: _KEEPER_TRAIT,
        "conf/Conf.scala": _CONF,
        "elsewhere/Caller.scala": f"package elsewhere\n\n{caller}",
    })

    assert _stored_calls(tmp_path) == {"Caller.calling": "store/Keeper.scala::Keeper.count"}


@pytest.mark.parametrize("shadow", [
    pytest.param(
        "class Shadow(store: conf.Conf) {\n"
        "  def f(k: store.Keeper) = k.count(\"a\")\n}\n",
        id="class-parameter",
    ),
    pytest.param(
        "class Shadow {\n"
        "  def f(store: conf.Conf)(k: store.Keeper) = k.count(\"a\")\n}\n",
        id="earlier-parameter-list",
    ),
    pytest.param(
        "class Shadow(store: conf.Conf) {\n"
        "  def f(store: store.Keeper) = store.count(\"a\")\n}\n",
        id="parameter-hiding-the-outer-value",
    ),
    pytest.param(
        "class Shadow(store: Missing) {\n"
        "  def f(k: store.Keeper) = k.count(\"a\")\n}\n",
        id="value-of-an-unknown-type",
    ),
    pytest.param(
        "class Shadow {\n  val store = Shadow.made()\n"
        "  def f(k: store.Keeper) = k.count(\"a\")\n}\n",
        id="value-of-no-declared-type",
    ),
])
def test_known_limit_a_value_that_shadows_a_package_still_reads_as_the_package(
    tmp_path, shadow,
):
    _build_committed(tmp_path, {
        _KEEPER: _KEEPER_TRAIT,
        "conf/Conf.scala": _CONF,
        "elsewhere/Shadow.scala": f"package elsewhere\n\n{shadow}",
    })

    assert _stored_calls(tmp_path)["Shadow.f"] == "store/Keeper.scala::Keeper.count"


def test_a_reader_already_in_the_change_list_is_read_again_for_a_new_member(tmp_path):
    without_limit = _PATH_KEEPER_SOURCE.replace("  def limit: Int = 1\n", "")
    reader = "app/store/Same.scala"
    updated = tmp_path / "updated"
    updated.mkdir()
    _build_committed(updated, {_PATH_KEEPER: without_limit, reader: _LIMIT_READERS[reader]})

    edited = {reader: _LIMIT_READERS[reader] + "// edited, not committed\n"}
    for uncommitted in (edited, {_PATH_KEEPER: _PATH_KEEPER_SOURCE}):
        _write(updated, uncommitted)
        assert build_or_update_graph(repo_root=str(updated), base="HEAD")["status"] == "ok"

    rebuilt = tmp_path / "rebuilt"
    rebuilt.mkdir()
    _build_committed(rebuilt, {_PATH_KEEPER: _PATH_KEEPER_SOURCE, **edited})
    assert _call_edges(updated) == _call_edges(rebuilt) == {
        (f"{reader}::Same.reading", f"{_PATH_KEEPER}::Keeper.limit"),
    }


def test_a_file_removed_outside_the_change_list_binds_the_readers_of_what_is_left(tmp_path):
    reader = "app/store/Same.scala"
    duplicate = "app/store/Duplicate.scala"
    _build_committed(tmp_path, {
        _PATH_KEEPER: _PATH_KEEPER_SOURCE,
        duplicate: "package app.store\n\ntrait Keeper {\n  def other: Int = 1\n}\n",
        reader: _LIMIT_READERS[reader],
    })
    assert _call_edges(tmp_path) == set()

    _write(tmp_path, {duplicate: None})
    _commit(tmp_path)
    assert build_or_update_graph(repo_root=str(tmp_path), base="HEAD")["status"] == "ok"

    assert _call_edges(tmp_path) == {
        (f"{reader}::Same.reading", f"{_PATH_KEEPER}::Keeper.limit"),
    }


def _files_writing(root: Path, names: set[str]) -> set[str]:
    with GraphStore(get_db_path(root)) as store:
        return _scala_files_writing(store, root.resolve(), names, set(), [])


@pytest.mark.parametrize("name, written, not_written", [
    pytest.param("limit", "k.limit", "k.limits + unlimit + limit_", id="word"),
    pytest.param("+", "a + b", "a - b", id="operator"),
    pytest.param("`a name`", "k.`a name`", "k.`a name too`", id="backticks"),
    pytest.param("na\u00efve", "k.na\u00efve", "k.na\u00efvet\u00e9", id="not-ascii"),
    pytest.param("limit_=", "k.limit_=(1)", "k.limit = 1", id="setter"),
    pytest.param("$anon", "k.$anon", "k.$anonymous", id="dollar"),
])
def test_a_changed_name_is_looked_for_as_a_whole_name(tmp_path, name, written, not_written):
    _build_committed(tmp_path, {
        "Writes.scala": f"class Writes {{\n  def run(k: K) = {written}\n}}\n",
        "Other.scala": f"class Other {{\n  def run(k: K) = {not_written}\n}}\n",
    })

    assert _files_writing(tmp_path, {name, "absent"}) == {"Writes.scala"}


def test_many_changed_names_are_looked_for_in_many_files(tmp_path):
    _build_committed(tmp_path, {
        f"pkg{number % 7}/Reader{number}.scala": (
            f"package pkg{number % 7}\n\nclass Reader{number}(k: K) {{\n"
            f"  def run = k.member{number}{'' if number % 4 == 0 else 'x'}\n}}\n"
        )
        for number in range(200)
    })

    assert _files_writing(tmp_path, {f"member{number}" for number in range(300)}) == {
        f"pkg{number % 7}/Reader{number}.scala" for number in range(0, 200, 4)
    }


def test_removing_a_second_declaration_of_a_name_binds_the_readers_of_the_first(tmp_path):
    readers = {name: _LIMIT_READERS[name] for name in ("app/store/Same.scala",)}
    duplicate = "app/store/Duplicate.scala"
    updated = tmp_path / "updated"
    updated.mkdir()
    _build_committed(updated, {
        _PATH_KEEPER: _PATH_KEEPER_SOURCE,
        duplicate: "package app.store\n\ntrait Keeper {\n  def other: Int = 1\n}\n",
        **readers,
    })
    assert _call_edges(updated) == set()

    _update(updated, {duplicate: None})

    assert _call_edges(updated) == {
        ("app/store/Same.scala::Same.reading", f"{_PATH_KEEPER}::Keeper.limit"),
    }


def test_the_files_read_again_for_a_changed_name_are_capped_with_a_warning(
    tmp_path, monkeypatch, caplog,
):
    monkeypatch.setattr("code_review_graph.incremental._MAX_DEPENDENT_FILES", 2)
    renamed = _PATH_KEEPER_SOURCE.replace("def limit", "def cap")
    _build_committed(tmp_path, {_PATH_KEEPER: renamed, **_LIMIT_READERS})

    with caplog.at_level("WARNING", logger="code_review_graph.incremental"):
        result = _update(tmp_path, {_PATH_KEEPER: _PATH_KEEPER_SOURCE})

    assert result["files_updated"] == 3
    assert "8 Scala files write a changed name; reading 2 of them again" in caplog.text
    assert len(_call_edges(tmp_path)) == 2

    _update(tmp_path, {"other/Unrelated.scala": _LIMIT_READERS["other/Unrelated.scala"] + "\n"})

    rebuilt = tmp_path / "rebuilt"
    rebuilt.mkdir()
    _build_committed(rebuilt, {_PATH_KEEPER: _PATH_KEEPER_SOURCE, **_LIMIT_READERS})
    assert _call_edges(tmp_path) == _call_edges(rebuilt)
