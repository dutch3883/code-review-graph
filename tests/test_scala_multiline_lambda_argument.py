"""Scala 3 code the bundled grammar cannot read keeps its classes and methods.

The Scala grammar in ``tree-sitter-language-pack`` below 1.0 does not read a lambda
argument whose body starts on the next line (``g(c =>⏎ h(c), 2)``). A class with several
of them became one parse error: its methods lost their class, so
``callers_of Class.method`` answered "not found", or were dropped. The fixture is such a
class with every identifier renamed. ``tree-sitter-scala`` 0.26 reads it.
"""

from pathlib import Path

from code_review_graph.parser import CodeParser

_FIXTURE = Path(__file__).parent / "fixtures" / "scala3_multiline_lambda_arguments.scala"


def test_methods_of_a_class_with_multiline_lambda_arguments_keep_their_class():
    nodes, _ = CodeParser().parse_bytes(_FIXTURE, _FIXTURE.read_bytes())

    classes = {
        (node.name, node.line_start, node.line_end) for node in nodes if node.kind == "Class"
    }
    members = {node.name: node.parent_name for node in nodes if node.kind == "Function"}
    assert classes == {("T2", 3, 105), ("T2", 107, 124)}
    assert members == dict.fromkeys(
        ["v9", "v44", "v62", "v75", "v82"]
        + ["v21", "v26", "v123", "v53", "v67", "v124", "v125", "v131"],
        "T2",
    )


def test_scala_falls_back_to_the_bundled_grammar_without_the_current_one(monkeypatch):
    from code_review_graph import parser

    monkeypatch.setitem(parser._CURRENT_GRAMMAR_MODULES, "scala", "tree_sitter_scala_absent")

    nodes, _ = CodeParser().parse_bytes(Path("/repo/A.scala"), b"class A {\n  def f: Int = 1\n}\n")

    assert {(node.kind, node.name) for node in nodes} >= {("Class", "A"), ("Function", "f")}
