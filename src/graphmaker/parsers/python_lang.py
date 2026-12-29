"""Python Tree-sitter parser adapter."""

from __future__ import annotations

import tree_sitter as ts

from graphmaker.parsers.base import EdgeRef, ParsedFile, SymbolDef
from graphmaker.parsers.ts_common import (
    first_line_signature,
    iter_descendants,
    node_text,
    parse_tree,
)


def _extract_py_docstring(body_node: ts.Node | None, source: bytes) -> str:
    if body_node is None:
        return ""
    for ch in body_node.children:
        if ch.type == "expression_statement" and ch.children:
            inner = ch.children[0]
            if inner.type == "string":
                raw = node_text(inner, source).strip()
                return raw.strip("\"' \n\t")[:300]
        if ch.type not in ("comment", "newline"):
            break
    return ""


def _extract_py_call_target(fn_node: ts.Node | None, source: bytes) -> str:
    if fn_node is None:
        return ""
    if fn_node.type in ("identifier", "attribute"):
        raw = node_text(fn_node, source).strip()
        if "\n" not in raw and len(raw) <= 80:
            return raw
    return ""


class PythonAdapter:
    """Tree-sitter adapter for Python files."""

    def parse(self, rel_path: str, text: str) -> ParsedFile:
        tree, source = parse_tree("python", text)
        parsed = ParsedFile(rel_path=rel_path, language="python")
        self._visit_block(tree.root_node, source, parsed, scope=[], current_class=None)
        return parsed

    def _collect_calls(self, body_node: ts.Node, source: bytes, src_qname: str, parsed: ParsedFile) -> None:
        for desc in iter_descendants(body_node):
            if desc.type == "call":
                fn_node = desc.child_by_field_name("function")
                target = _extract_py_call_target(fn_node, source)
                if target:
                    parsed.edges.append(
                        EdgeRef(
                            src_qname=src_qname,
                            dst_raw_name=target,
                            edge_type="calls",
                            call_line=desc.start_point[0] + 1,
                            confidence="inferred",
                        )
                    )

    def _visit_block(
        self,
        container: ts.Node,
        source: bytes,
        parsed: ParsedFile,
        *,
        scope: list[str],
        current_class: str | None,
    ) -> None:
        for node in container.children:
            t = node.type
            if t == "import_statement":
                for ch in iter_descendants(node):
                    if ch.type == "dotted_name":
                        mod = node_text(ch, source).strip()
                        if mod:
                            parsed.edges.append(
                                EdgeRef(
                                    src_qname=None,
                                    dst_raw_name=mod,
                                    edge_type="imports",
                                    call_line=node.start_point[0] + 1,
                                    confidence="resolved",
                                )
                            )
                continue

            if t == "import_from_statement":
                mod_node = node.child_by_field_name("module_name")
                mod_name = node_text(mod_node, source).strip()
                imported_names: list[str] = []
                for ch in node.children:
                    if ch.type == "dotted_name" and ch is not mod_node:
                        imported_names.append(node_text(ch, source).strip())
                    elif ch.type == "aliased_import":
                        n = ch.child_by_field_name("name")
                        if n is not None:
                            imported_names.append(node_text(n, source).strip())
                if mod_name:
                    parsed.edges.append(
                        EdgeRef(
                            src_qname=None,
                            dst_raw_name=mod_name,
                            edge_type="imports",
                            call_line=node.start_point[0] + 1,
                            confidence="resolved",
                            extra={"names": imported_names} if imported_names else {},
                        )
                    )
                continue

            if t == "decorated_definition":
                decorators = [
                    node_text(ch, source).strip()
                    for ch in node.children
                    if ch.type == "decorator"
                ]
                defn = node.child_by_field_name("definition")
                if defn is not None:
                    self._handle_def(defn, source, parsed, scope=scope, current_class=current_class, decorators=decorators)
                continue

            if t in ("class_definition", "function_definition"):
                self._handle_def(node, source, parsed, scope=scope, current_class=current_class, decorators=[])

    def _handle_def(
        self,
        node: ts.Node,
        source: bytes,
        parsed: ParsedFile,
        *,
        scope: list[str],
        current_class: str | None,
        decorators: list[str],
    ) -> None:
        t = node.type
        name_node = node.child_by_field_name("name")
        name = node_text(name_node, source).strip()
        if not name:
            return
        qname = ".".join([*scope, name]) if scope else name
        body = node.child_by_field_name("body")

        if t == "class_definition":
            parsed.symbols.append(
                SymbolDef(
                    name=name,
                    qualified_name=qname,
                    kind="class",
                    signature=first_line_signature(node, source),
                    start_line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    parent_qname=current_class,
                    docstring=_extract_py_docstring(body, source),
                    is_test=name.startswith("Test"),
                    extra={"decorators": decorators} if decorators else {},
                )
            )
            if not scope:
                parsed.exports.append(name)
            supers = node.child_by_field_name("superclasses")
            if supers is not None:
                for ch in supers.children:
                    if ch.type in ("identifier", "attribute"):
                        base = node_text(ch, source).strip()
                        if base and base != "object":
                            parsed.edges.append(
                                EdgeRef(
                                    src_qname=qname,
                                    dst_raw_name=base,
                                    edge_type="inherits",
                                    call_line=ch.start_point[0] + 1,
                                    confidence="resolved",
                                )
                            )
            if body is not None:
                self._visit_block(body, source, parsed, scope=[*scope, name], current_class=qname)
            return

        if t == "function_definition":
            is_test = name.startswith("test_") or any("pytest" in d for d in decorators)
            kind = "method" if current_class else "function"
            parsed.symbols.append(
                SymbolDef(
                    name=name,
                    qualified_name=qname,
                    kind=kind,
                    signature=first_line_signature(node, source),
                    start_line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    parent_qname=current_class,
                    docstring=_extract_py_docstring(body, source),
                    visibility="private" if name.startswith("_") and not name.startswith("__") else "public",
                    is_test=is_test,
                    extra={"decorators": decorators} if decorators else {},
                )
            )
            if not scope and not name.startswith("_"):
                parsed.exports.append(name)
            if body is not None:
                self._collect_calls(body, source, qname, parsed)
