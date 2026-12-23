"""A JS/TS re-export (`export ... from './x'`) is a dependency of the barrel on `./x`.

Without an IMPORTS_FROM edge for it, `importers_of` a module that is only
reached through a barrel file answers with no importers.
"""

from pathlib import Path

import pytest

from code_review_graph.parser import CodeParser


def _import_targets(tmp_path: Path, barrel_source: str, suffix: str = ".ts") -> list[str]:
    (tmp_path / "queries.ts").write_text("export const QUERY = 1;\n", encoding="utf-8")
    barrel = tmp_path / f"index{suffix}"
    barrel.write_text(barrel_source, encoding="utf-8")
    _, edges = CodeParser().parse_file(barrel)
    return [edge.target for edge in edges if edge.kind == "IMPORTS_FROM"]


@pytest.mark.parametrize("statement", [
    "export * from './queries';",
    "export * as queries from './queries';",
    "export { QUERY } from './queries';",
    "export { QUERY as RENAMED } from './queries';",
    "export type { QUERY } from './queries';",
])
def test_reexport_links_the_barrel_to_the_module(tmp_path, statement):
    assert _import_targets(tmp_path, statement + "\n") == [str(tmp_path / "queries.ts")]


@pytest.mark.parametrize("suffix", [".js", ".tsx"])
def test_reexport_links_in_javascript_and_tsx(tmp_path, suffix):
    targets = _import_targets(tmp_path, "export * from './queries';\n", suffix)
    assert targets == [str(tmp_path / "queries.ts")]


@pytest.mark.parametrize("statement", [
    "export const name = './queries';",
    "export default './queries';",
    "const QUERY = 1;\nexport { QUERY };",
])
def test_export_without_a_source_module_links_nothing(tmp_path, statement):
    assert _import_targets(tmp_path, statement + "\n") == []
