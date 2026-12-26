"""A Scala call with arguments binds by the declared type of its receiver.

``client.refresh(c)`` on a ``client: ShoClient`` calls ``ShoClient.refresh``. It used to
be bound by name alone: to the first ``refresh`` in the file, or across files to every
``refresh`` in the repository, so ``callers_of LazClient.refresh`` listed callers whose
receiver is a ``ShoClient``.

From dutch3883/code-review-graph#3.
"""

from pathlib import Path

import pytest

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
