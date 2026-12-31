"""Which class a name means, and which ancestor declares an inherited method.

``this.handle()`` in ``Leaf`` runs ``Alpha.handle`` when ``Leaf extends Alpha``
and only ``Alpha`` declares ``handle``. The parser reads one file, so it writes
``<leaf file>::Leaf.handle``, which names no node, and ``callers_of`` on
``Alpha.handle`` finds nothing. The same goes for ``pet.getName()`` when
``getName`` is declared on ``Pet``'s base class. See: #984

This index answers both questions from the stored graph:

* A class is known by its qualified name, never by its short name alone. Two
  files may each declare a ``Widget``.
* A name in an ``extends`` clause, or a declared receiver type, means a class
  only when the file says which one: the same file, a file it imports, a Java
  ``java_type`` or same-package class, or a PHP class in the same namespace.
* An inherited method is the nearest one up the superclass chain. Where a class
  has more than one parent that could hold code (Python), it must be the only
  declaration among all ancestors, so no lookup order can pick another. A
  parent the graph cannot name stops the walk, because it may declare the
  method itself.

Contributed in idea by #1036 (Anthony Ala).
"""

from __future__ import annotations

import json
import sqlite3
from functools import cached_property
from typing import Iterable, Mapping, Optional

#: Languages where a class has one superclass and its other parents are
#: interfaces. A parent the graph cannot name is then taken to be an interface
#: when another parent is a known class.
_SINGLE_SUPERCLASS = frozenset({
    "java", "csharp", "typescript", "tsx", "javascript", "php",
})

#: ``reference_form`` of a REFERENCES edge the parser wrote for a use of a
#: Scala type, to be bound by ``ScalaDeclarations.resolve_type``.
SCALA_TYPE_REFERENCE = "scala_type"

#: Set on the Class node of a Scala ``object``. A class and its companion
#: object share one name, and only this tells their two nodes apart.
SCALA_OBJECT_KEY = "scala_object"

#: Set on the Function node of a Scala member value: ``val``, ``lazy_val`` or ``given``.
SCALA_MEMBER_VALUE_KEY = "scala_kind"

def is_scala_type_reference(extra: Optional[dict]) -> bool:
    """Is this a use of a Scala type, which a class and its companion object share?

    The two are one type under one name in one file, so that name is no
    ambiguity for the use. Unbound, it is no evidence for a same-named thing.
    """
    return bool(extra) and extra.get("reference_form") == SCALA_TYPE_REFERENCE


#: Types every Scala file sees without an import (``scala``, ``Predef``,
#: ``java.lang``). A use of one that no type of the graph answers is no edge.
SCALA_UNIMPORTED_TYPES = frozenset({
    "Any", "AnyRef", "AnyVal", "Array", "BigDecimal", "BigInt", "Boolean", "Byte",
    "Char", "Double", "Either", "Exception", "Float", "Function", "IndexedSeq",
    "Int", "Integer", "Iterable", "Iterator", "Left", "List", "Long", "Map", "Nil",
    "None", "Nothing", "Null", "Numeric", "Object", "Option", "Ordering",
    "PartialFunction", "Product", "Range", "Right", "RuntimeException", "Seq",
    "Serializable", "Set", "Short", "Some", "String", "StringBuilder", "Throwable",
    "Tuple", "Unit", "Vector",
})

# A file without a package clause declares into the empty package.
_SCALA_EMPTY_PACKAGE = ("",)

#: How far up a chain to walk before giving up.
_MAX_DEPTH = 32


def _load_extra(raw: Optional[str]) -> dict:
    try:
        payload = json.loads(raw or "{}")
    except (TypeError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _is_interface(language: str, extra: dict) -> bool:
    """Does this Class node hold no code a subclass inherits through extends?"""
    if language == "java":
        return extra.get("java_kind") == "interface"
    if language in ("typescript", "tsx"):
        return extra.get("typescript_kind") in (
            "interface_declaration", "type_alias_declaration",
        )
    if language == "php":
        return extra.get("php_kind") in ("interface", "trait")
    return False


def _strip_type(raw: str) -> str:
    """``Base<T>`` -> ``Base``; ``Foo[]`` -> ``Foo``; whitespace trimmed."""
    text = raw.strip()
    for stop in ("<", "(", "["):
        text = text.split(stop, 1)[0]
    return text.strip()


def _strings(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(item for item in value if isinstance(item, str) and item)


def _only(candidates: Iterable[Optional[str]]) -> Optional[str]:
    unique = set(candidates)
    return next(iter(unique)) if len(unique) == 1 else None


def _scala_member(package: str, outer: str, name: str) -> str:
    return ".".join(part for part in (package, outer, name) if part)


class ScalaDeclarations:
    """What a dotted Scala name declares, and in which file.

    An import names a member of a package, never a file, so import evidence,
    ``importers_of``, the impact seeds and the binding of a type use all ask
    here which declaration a package and a name mean.
    """

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self._packages: dict[str, tuple[str, ...]] = {}
        # Outer packages a chained ``package a`` / ``package b`` keeps in scope.
        self._enclosing: dict[str, tuple[str, ...]] = {}
        self._package_files: dict[str, set[str]] = {}
        for row in conn.execute(
            "SELECT file_path, extra FROM nodes "
            "WHERE kind = 'File' AND extra LIKE '%\"scala_packages\"%'"
        ):
            extra = _load_extra(row["extra"])
            packages = _strings(extra.get("scala_packages"))
            if not packages:
                continue
            self._packages[row["file_path"]] = packages
            self._enclosing[row["file_path"]] = _strings(
                extra.get("scala_enclosing_packages"),
            )
            for package in packages:
                self._package_files.setdefault(package, set()).add(row["file_path"])

    @cached_property
    def _declared(self) -> tuple[
        dict[str, set[str]], dict[str, Optional[str]], dict[tuple[str, str], set[str]],
    ]:
        """(dotted name -> its files, dotted name -> its type, (file, name) -> its types)."""
        files: dict[str, set[str]] = {}
        types: dict[str, Optional[str]] = {}
        in_file: dict[tuple[str, str], set[str]] = {}
        # (file, outer class, name) -> a class and its companion object, two
        # nodes that are one type.
        companions: dict[tuple[str, str, str], list[str]] = {}
        for row in self._conn.execute(
            "SELECT qualified_name, name, file_path, parent_name, kind FROM nodes "
            "WHERE language = 'scala' AND (kind = 'Class' "
            "OR (kind != 'File' AND COALESCE(parent_name, '') = ''))"
        ):
            declaration = (row["file_path"], row["parent_name"] or "", row["name"])
            # Only a file of the empty package can import from it, and the
            # text of such an import is a bare name any language may write.
            if row["file_path"] in self._packages:
                for dotted in self._dotted_names(*declaration):
                    files.setdefault(dotted, set()).add(row["file_path"])
            if row["kind"] == "Class":
                companions.setdefault(declaration, []).append(row["qualified_name"])
        for (file_path, outer, name), nodes in companions.items():
            # The node stored first keeps the plain name, which sorts first.
            standing = min(nodes)
            in_file.setdefault((file_path, name), set()).add(standing)
            for dotted in self._dotted_names(file_path, outer, name):
                # Two declarations of one name are no evidence for either.
                types[dotted] = standing if dotted not in types else None
        return files, types, in_file

    def _dotted_names(self, file_path: str, outer: str, name: str) -> list[str]:
        return [
            _scala_member(package, outer, name)
            for package in self._packages.get(file_path, _SCALA_EMPTY_PACKAGE)
        ]

    def declares_anything(self) -> bool:
        return bool(self._declared[0])

    def files_declaring(self, import_text: str) -> set[str]:
        """The files an import of *import_text* is evidence for.

        ``pkg.*`` is every file of the package. ``pkg.Name``, also when a
        member or ``.*`` follows it, is only the files declaring ``Name``.
        """
        owner, _, member = import_text.rpartition(".")
        if member != "*":
            owner = import_text
        elif owner in self._package_files:
            return self._package_files[owner]
        files = self._declared[0]
        while owner:
            if owner in files:
                return files[owner]
            owner = owner.rpartition(".")[0]
        return set()

    def imports_member(
        self, imports: Iterable[str], file_path: str, owner: str, name: str,
    ) -> bool:
        """Does one of *imports* name *name* of *owner* in *file_path*, or all its members?

        ``import pkg.Obj.name`` and ``import pkg.Obj.*`` put ``name`` in scope
        on its own; ``import pkg.Obj`` does not.
        """
        spelled = set(self._dotted_names(file_path, owner, name))
        spelled.update(f"{dotted}.*" for dotted in self._dotted_names(file_path, "", owner))
        return not spelled.isdisjoint(imports)

    def import_targets(
        self, file_path: str, declarations: Iterable[tuple[str, str]],
    ) -> tuple[set[str], set[str]]:
        """Import texts that name *declarations* (outer class, name) of a file.

        (by name, by package): ``<package>.<Name>`` and ``<package>.*``.
        """
        packages = self._packages.get(file_path, ())
        return (
            {
                _scala_member(package, outer, name)
                for package in packages for outer, name in declarations
            },
            {f"{package}.*" for package in packages},
        )

    def files_in_scope_of(self, packages: Iterable[str]) -> set[str]:
        """Scala files that can name a declaration of one of *packages*.

        A file of the package, a file a chained clause puts inside it, and a file
        whose import starts with the package or, read from an outer package, with
        the end of its name. Wider than Scala's rule, never narrower.
        """
        wanted = set(packages)
        scala_files = {
            row["file_path"] for row in self._conn.execute(
                "SELECT DISTINCT file_path FROM nodes WHERE language = 'scala'",
            )
        }
        in_scope = {
            file_path for file_path in scala_files
            if not wanted.isdisjoint((
                *self._packages.get(file_path, _SCALA_EMPTY_PACKAGE),
                *self._enclosing.get(file_path, ()),
            ))
        }
        import_prefixes = tuple({
            f"{'.'.join(parts[start:])}."
            for parts in (package.split(".") for package in wanted if package)
            for start in range(len(parts))
        })
        if import_prefixes:
            in_scope.update(
                row["file_path"] for row in self._conn.execute(
                    "SELECT DISTINCT file_path, target_qualified FROM edges "
                    "WHERE kind = 'IMPORTS_FROM'",
                )
                if row["file_path"] in scala_files
                and row["target_qualified"].startswith(import_prefixes)
            )
        return in_scope

    def resolve_type(
        self, written: str, context_file: str, imports: Iterable[str],
    ) -> Optional[str]:
        """The one class a use written *written* in *context_file* means.

        Scala scoping, nearest first: the file, a wildcard import, the file's
        package, then each outer package a chained clause keeps in scope.
        *written* with a dot is the full name an import gave. The first step
        that names the type ends the search, even when it names two.
        """
        if "." in written:
            return self._declaration(written, context_file)
        _, types, in_file = self._declared
        same_file = in_file.get((context_file, written))
        if same_file:
            return _only(same_file)
        wildcard_imported = [
            declared
            for target in imports if target.endswith(".*")
            if (declared := self._declaration(f"{target[:-2]}.{written}", context_file))
        ]
        if wildcard_imported:
            return _only(wildcard_imported)
        own_packages = self._packages.get(context_file, _SCALA_EMPTY_PACKAGE)
        outer_packages = ((outer,) for outer in self._enclosing.get(context_file, ()))
        for packages in (own_packages, *outer_packages):
            in_package = [
                types[dotted]
                for dotted in (_scala_member(package, "", written) for package in packages)
                if dotted in types
            ]
            if in_package:
                return _only(in_package)
        return None

    def named_type(
        self, written: str, context_file: str, imports: Mapping[str, str],
    ) -> Optional[str]:
        """``resolve_type`` of a name the source wrote short: a named import gives its full name."""
        head, dot, rest = _strip_type(written).partition(".")
        return self.resolve_type(f"{imports.get(head, head)}{dot}{rest}", context_file, imports)

    def value_members(self, declaration: Optional[str], members: Iterable[str]) -> list[str]:
        """Those of *members* (qualified names) a value whose type is *declaration* has.

        A class and its companion object are one owner name, but a value of the
        class has none of the members the object declares.
        """
        return [
            member for member in members
            if member.rpartition(".")[0] == declaration
            and member not in self._companion_object_members
        ]

    @cached_property
    def _companion_object_members(self) -> frozenset[str]:
        # (file, dotted owner) -> line spans of its (classes, objects)
        spans: dict[tuple[str, str], tuple[list[range], list[range]]] = {}
        for row in self._conn.execute(
            "SELECT file_path, name, parent_name, line_start, line_end, extra FROM nodes "
            "WHERE language = 'scala' AND kind = 'Class'"
        ):
            owner = _scala_member("", row["parent_name"] or "", row["name"])
            is_object = _load_extra(row["extra"]).get(SCALA_OBJECT_KEY) is True
            spans.setdefault((row["file_path"], owner), ([], []))[is_object].append(
                range(row["line_start"] or 0, (row["line_end"] or 0) + 1),
            )
        companions = {
            owner: (classes, objects)
            for owner, (classes, objects) in spans.items() if classes and objects
        }
        if not companions:
            return frozenset()
        members: set[str] = set()
        for row in self._conn.execute(
            "SELECT qualified_name, file_path, parent_name, line_start FROM nodes "
            "WHERE language = 'scala' AND kind IN ('Function', 'Test') "
            "AND parent_name IS NOT NULL"
        ):
            classes, objects = companions.get(
                (row["file_path"], row["parent_name"]), ((), ()),
            )
            line = row["line_start"]
            if any(line in span for span in objects) and not any(
                line in span for span in classes
            ):
                members.add(row["qualified_name"])
        return frozenset(members)

    def _declaration(self, dotted: str, context_file: str) -> Optional[str]:
        """The class *dotted* names, absolutely or from inside the file's package.

        ``import model.Color`` written in ``app.use`` can mean ``app.model.Color``.
        """
        types = self._declared[1]
        if dotted in types:
            return types[dotted]
        relative: list[str] = []
        for package in self._packages.get(context_file, ()):
            while package:
                found = types.get(f"{package}.{dotted}")
                if found:
                    relative.append(found)
                    break
                package = package.rpartition(".")[0]
        return _only(relative)


class InheritanceIndex:
    """Class identities, their parents and their methods, read once from a graph.

    ``import_targets`` maps each file to the files it imports, as
    ``GraphStore._import_evidence`` builds it. ``raw_imports`` maps a file to
    the imports that name no file, short name to full name: a Java test under
    ``src/test`` imports ``org.acme.owner.Owner`` that way. The full name finds
    the class, or shows it comes from outside the graph, so a same-package class
    with that short name is not mistaken for it.
    """

    def __init__(
        self,
        conn: sqlite3.Connection,
        import_targets: dict[str, set[str]],
        raw_imports: dict[str, dict[str, str]],
    ) -> None:
        self._imports = import_targets
        self._raw_imports = raw_imports
        self.scala = ScalaDeclarations(conn)
        # qualified name -> (short name, file, language, is_interface)
        self._classes: dict[str, tuple[str, str, str, bool]] = {}
        self._by_name: dict[str, list[str]] = {}
        self._java_fqcn: dict[str, Optional[str]] = {}
        self._java_package: dict[str, str] = {}
        for row in conn.execute(
            "SELECT qualified_name, name, file_path, parent_name, language, extra "
            "FROM nodes WHERE kind = 'Class'"
        ):
            qualified = row["qualified_name"]
            language = row["language"] or ""
            extra = _load_extra(row["extra"])
            self._classes[qualified] = (
                row["name"], row["file_path"], language,
                _is_interface(language, extra),
            )
            self._by_name.setdefault(row["name"], []).append(qualified)
            package = extra.get("java_package")
            if language == "java" and isinstance(package, str) and package:
                self._java_package.setdefault(row["file_path"], package)
                outer = f"{row['parent_name']}." if row["parent_name"] else ""
                fqcn = f"{package}.{outer}{row['name']}"
                # Two nodes for one name is no evidence for either.
                self._java_fqcn[fqcn] = (
                    qualified if fqcn not in self._java_fqcn else None
                )

        self._php_namespaces: dict[str, set[str]] = {}
        for row in conn.execute(
            "SELECT file_path, extra FROM nodes "
            "WHERE kind = 'File' AND extra LIKE '%\"php_namespaces\"%'"
        ):
            declared = _load_extra(row["extra"]).get("php_namespaces")
            if isinstance(declared, list):
                self._php_namespaces[row["file_path"]] = {
                    ns for ns in declared if isinstance(ns, str) and ns
                }
        # ``App\Mail\Mailer`` -> its class node, like ``_java_fqcn``.
        self._php_fqn: dict[str, Optional[str]] = {}
        for qualified, (name, file_path, language, _) in self._classes.items():
            if language != "php":
                continue
            for namespace in self._php_namespaces.get(file_path, ()):
                fqn = f"{namespace}\\{name}"
                self._php_fqn[fqn] = qualified if fqn not in self._php_fqn else None

        # (class, method name) -> the method node. A method's qualified name is
        # ``<file>::<parent_name>.<name>``, so its class is everything before
        # the last dot.
        self._methods: dict[tuple[str, str], list[str]] = {}
        for row in conn.execute(
            "SELECT qualified_name, name FROM nodes "
            "WHERE kind IN ('Function', 'Test') AND parent_name IS NOT NULL"
        ):
            owner = row["qualified_name"].rpartition(".")[0]
            if owner in self._classes:
                self._methods.setdefault((owner, row["name"]), []).append(
                    row["qualified_name"],
                )

        self._raw_parents: dict[str, list[tuple[str, dict]]] = {}
        for row in conn.execute(
            "SELECT source_qualified, target_qualified, extra FROM edges "
            "WHERE kind = 'INHERITS'"
        ):
            if row["source_qualified"] in self._classes:
                self._raw_parents.setdefault(row["source_qualified"], []).append(
                    (row["target_qualified"], _load_extra(row["extra"])),
                )

        self._parents: dict[str, tuple[list[str], bool]] = {}
        self._inherited: dict[tuple[str, str], Optional[str]] = {}

    # -- Lookups ------------------------------------------------------------

    def is_class(self, qualified_name: str) -> bool:
        return qualified_name in self._classes

    def has_parents(self, qualified_name: str) -> bool:
        return qualified_name in self._raw_parents

    def java_package(self, file_path: str) -> Optional[str]:
        """The package a Java file declares, as the parser recorded it."""
        return self._java_package.get(file_path)

    def method_of(self, class_name: str, method: str) -> Optional[str]:
        """The method *class_name* declares itself, if any."""
        return next(iter(self._methods.get((class_name, method), ())), None)

    def value_method(self, class_name: str, method: str) -> Optional[str]:
        """The method a value whose type is *class_name* has from that type itself, if any."""
        declared = self._methods.get((class_name, method), [])
        if class_name in self._classes and self._classes[class_name][2] == "scala":
            declared = self.scala.value_members(class_name, declared)
        return next(iter(declared), None)

    def resolve_type(
        self, raw: str, context_file: str, language: str,
    ) -> Optional[str]:
        """The one class *raw* can mean when written in *context_file*.

        None when the file gives no evidence, when two classes fit, or when the
        name comes from outside the graph.
        """
        text = _strip_type(raw)
        if language == "scala":
            return self.scala.named_type(
                text, context_file, self._raw_imports.get(context_file, {}),
            )
        if language == "php":
            absolute = text.startswith("\\")
            namespace, _, name = text.strip("\\").rpartition("\\")
        else:
            absolute = False
            namespace, name = "", text.rpartition(".")[2]
        candidates = self._by_name.get(name, [])
        if not candidates:
            return None
        if namespace:
            # ``\App\Base`` or ``Sub\Base``: the namespace says which. A
            # relative one sits under the file's namespace, or under the
            # namespace a ``use`` gave its first part.
            wanted = {namespace}
            if not absolute:
                head, _, rest = namespace.partition("\\")
                wanted = {
                    f"{ns}\\{namespace}"
                    for ns in self._php_namespaces.get(context_file, ())
                }
                for target in self._imports.get(context_file, ()):
                    if target.rpartition("\\")[2] == head and "\\" in target:
                        wanted.add(f"{target}\\{rest}" if rest else target)
            return self._only([
                c for c in candidates
                if self._php_namespaces.get(self._classes[c][1], set()) & wanted
            ])
        same_file = [c for c in candidates if self._classes[c][1] == context_file]
        if same_file:
            return self._only(same_file)
        full_name = self._raw_imports.get(context_file, {}).get(name)
        if full_name is not None and language == "java":
            # None when the class is outside the graph (``java.util.Date``).
            return self._java_fqcn.get(full_name)
        if full_name is not None and language == "php":
            return self._php_fqn.get(full_name.strip("\\"))
        imported_files = self._imports.get(context_file, set())
        imported = [c for c in candidates if self._classes[c][1] in imported_files]
        if imported:
            return self._only(imported)
        if language == "java":
            package = self._java_package.get(context_file)
            if package:
                return self._only([
                    c for c in candidates
                    if self._java_package.get(self._classes[c][1]) == package
                ])
        if language == "php":
            namespaces = self._php_namespaces.get(context_file, set())
            if namespaces:
                return self._only([
                    c for c in candidates
                    if self._php_namespaces.get(self._classes[c][1], set())
                    & namespaces
                ])
        return None

    def ancestors(self, class_name: str) -> set[str]:
        """Every class the graph can name that *class_name* inherits from."""
        found: set[str] = set()
        frontier = [class_name] if class_name in self._classes else []
        while frontier:
            for parent in self._parents_of(frontier.pop())[0]:
                if parent not in found:
                    found.add(parent)
                    frontier.append(parent)
        return found

    def inherited_method(self, class_name: str, method: str) -> Optional[str]:
        """The ancestor method a call to *method* on *class_name* runs, if sure.

        The class itself is not consulted: callers check ``method_of`` first.
        """
        key = (class_name, method)
        if key not in self._inherited:
            self._inherited[key] = self._walk(class_name, method)
        return self._inherited[key]

    # -- Internals ------------------------------------------------------------

    @staticmethod
    def _only(candidates: list[str]) -> Optional[str]:
        unique = set(candidates)
        return next(iter(unique)) if len(unique) == 1 else None

    def _resolve_parent(self, child: str, raw: str, extra: dict) -> Optional[str]:
        if raw in self._classes:
            return raw
        _, child_file, language, _ = self._classes[child]
        if language == "java":
            java_type = extra.get("java_type")
            if isinstance(java_type, str) and "." in _strip_type(java_type):
                # The parser read the imports and the package for us.
                return self._java_fqcn.get(_strip_type(java_type))
        return self.resolve_type(raw, child_file, language)

    def _parents_of(self, class_name: str) -> tuple[list[str], bool]:
        """(parents that can hold inherited code, whether any parent is unknown)."""
        if class_name not in self._parents:
            child_is_interface = self._classes[class_name][3]
            known: list[str] = []
            unknown = False
            for raw, extra in self._raw_parents.get(class_name, ()):
                parent = self._resolve_parent(class_name, raw, extra)
                if parent is None:
                    unknown = True
                elif parent == class_name:
                    continue
                elif self._classes[parent][3] and not child_is_interface:
                    # An implemented interface hands down no method body.
                    continue
                elif parent not in known:
                    known.append(parent)
            self._parents[class_name] = (known, unknown)
        return self._parents[class_name]

    def _walk(self, class_name: str, method: str) -> Optional[str]:
        current = class_name
        seen = {current}
        for _ in range(_MAX_DEPTH):
            parents, unknown = self._parents_of(current)
            if len(parents) > 1:
                return self._only_declaration(current, method)
            if not parents:
                return None
            if unknown and self._classes[current][2] not in _SINGLE_SUPERCLASS:
                return None
            parent = parents[0]
            if parent in seen:
                return None
            seen.add(parent)
            found = self.method_of(parent, method)
            if found:
                return found
            current = parent
        return None

    def _only_declaration(self, class_name: str, method: str) -> Optional[str]:
        """The one ancestor declaring *method*, when every ancestor is known."""
        found: set[str] = set()
        seen = {class_name}
        frontier = [class_name]
        for _ in range(_MAX_DEPTH):
            if not frontier:
                break
            next_frontier: list[str] = []
            for current in frontier:
                parents, unknown = self._parents_of(current)
                if unknown:
                    return None
                for parent in parents:
                    if parent in seen:
                        continue
                    seen.add(parent)
                    declared = self.method_of(parent, method)
                    if declared:
                        found.add(declared)
                    next_frontier.append(parent)
            frontier = next_frontier
        else:
            return None
        return next(iter(found)) if len(found) == 1 else None
