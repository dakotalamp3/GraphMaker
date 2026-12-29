"""C# Tree-sitter parser adapter."""

from __future__ import annotations

import tree_sitter as ts

from graphmaker.parsers.base import EdgeRef, ParsedFile, SymbolDef
from graphmaker.parsers.ts_common import (
    extract_leading_comment,
    first_line_signature,
    iter_descendants,
    node_text,
    parse_tree,
)

_CS_TEST_ATTRS = frozenset({"Fact", "Theory", "Test", "TestMethod", "TestCase"})


class CSharpAdapter:
    """Tree-sitter adapter for C# source files."""

    def parse(self, rel_path: str, text: str) -> ParsedFile:
        tree, source = parse_tree("csharp", text)
        lines = text.splitlines()
        parsed = ParsedFile(rel_path=rel_path, language="csharp")
        self._visit(tree.root_node, source, lines, parsed, scope=[], current_type=None)
        return parsed

    def _collect_calls(self, body_node: ts.Node, source: bytes, src_qname: str, parsed: ParsedFile) -> None:
        for desc in iter_descendants(body_node):
            if desc.type == "invocation_expression":
                fn = desc.child_by_field_name("function")
                raw = node_text(fn, source).strip()
                if raw and "\n" not in raw and len(raw) <= 80:
                    parsed.edges.append(
                        EdgeRef(
                            src_qname=src_qname,
                            dst_raw_name=raw,
                            edge_type="calls",
                            call_line=desc.start_point[0] + 1,
                            confidence="inferred",
                        )
                    )
            elif desc.type == "object_creation_expression":
                t_node = desc.child_by_field_name("type")
                raw = node_text(t_node, source).strip()
                if raw and "\n" not in raw and len(raw) <= 80:
                    parsed.edges.append(
                        EdgeRef(
                            src_qname=src_qname,
                            dst_raw_name=raw.split("<", 1)[0],
                            edge_type="calls",
                            call_line=desc.start_point[0] + 1,
                            confidence="inferred",
                        )
                    )

    def _has_test_attr(self, node: ts.Node, source: bytes) -> bool:
        for ch in node.children:
            if ch.type == "attribute_list":
                txt = node_text(ch, source)
                if any(a in txt for a in _CS_TEST_ATTRS):
                    return True
        return False

    def _visit(
        self,
        node: ts.Node,
        source: bytes,
        lines: list[str],
        parsed: ParsedFile,
        *,
        scope: list[str],
        current_type: str | None,
    ) -> None:
        t = node.type

        if t == "using_directive":
            raw = node_text(node, source).strip().removeprefix("using").rstrip(";").strip()
            if raw:
                parsed.edges.append(
                    EdgeRef(
                        src_qname=None,
                        dst_raw_name=raw,
                        edge_type="imports",
                        call_line=node.start_point[0] + 1,
                        confidence="resolved",
                    )
                )
            return

        if t in ("namespace_declaration", "file_scoped_namespace_declaration"):
            name_node = node.child_by_field_name("name")
            ns = node_text(name_node, source).strip()
            new_scope = [*scope, ns] if ns else scope
            body = node.child_by_field_name("body")
            if body is not None:
                for ch in body.children:
                    self._visit(ch, source, lines, parsed, scope=new_scope, current_type=None)
            else:
                # file-scoped namespace: siblings after it belong to this scope
                for ch in node.children:
                    if ch is not name_node and ch.type not in ("namespace", ";"):
                        self._visit(ch, source, lines, parsed, scope=new_scope, current_type=None)
            return

        if t in (
            "class_declaration",
            "struct_declaration",
            "interface_declaration",
            "record_declaration",
            "enum_declaration",
        ):
            name_node = node.child_by_field_name("name")
            name = node_text(name_node, source).strip()
            if not name:
                return
            qname = ".".join([*scope, name]) if scope else name
            kind = t.replace("_declaration", "")
            parsed.symbols.append(
                SymbolDef(
                    name=name,
                    qualified_name=qname,
                    kind=kind,
                    signature=first_line_signature(node, source),
                    start_line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    parent_qname=current_type or (".".join(scope) or None),
                    docstring=extract_leading_comment(lines, node.start_point[0] + 1),
                )
            )
            for ch in node.children:
                if ch.type == "base_list":
                    for bch in ch.children:
                        if bch.type in ("identifier", "qualified_name", "generic_name", "simple_base_type"):
                            bname = node_text(bch, source).strip().split("<", 1)[0]
                            if bname:
                                etype = "implements" if bname.startswith("I") and len(bname) > 1 and bname[1].isupper() else "inherits"
                                parsed.edges.append(
                                    EdgeRef(
                                        src_qname=qname,
                                        dst_raw_name=bname,
                                        edge_type=etype,
                                        call_line=bch.start_point[0] + 1,
                                        confidence="resolved",
                                    )
                                )
            body = node.child_by_field_name("body")
            if body is not None:
                for ch in body.children:
                    self._visit(ch, source, lines, parsed, scope=[*scope, name], current_type=qname)
            return

        if t in ("method_declaration", "constructor_declaration"):
            name_node = node.child_by_field_name("name")
            name = node_text(name_node, source).strip()
            if not name:
                return
            qname = ".".join([*scope, name]) if scope else name
            kind = "constructor" if t == "constructor_declaration" else "method"
            parsed.symbols.append(
                SymbolDef(
                    name=name,
                    qualified_name=qname,
                    kind=kind,
                    signature=first_line_signature(node, source),
                    start_line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    parent_qname=current_type,
                    docstring=extract_leading_comment(lines, node.start_point[0] + 1),
                    is_test=self._has_test_attr(node, source),
                )
            )
            body = node.child_by_field_name("body")
            if body is not None:
                self._collect_calls(body, source, qname, parsed)
            return

        # Handle file-scoped namespace siblings on root compilation_unit
        if t == "compilation_unit":
            cur_scope = list(scope)
            for ch in node.children:
                if ch.type == "file_scoped_namespace_declaration":
                    n = ch.child_by_field_name("name")
                    ns = node_text(n, source).strip()
                    if ns:
                        cur_scope = [ns]
                    for sub in ch.children:
                        if sub is not n and sub.type not in ("namespace", ";"):
                            self._visit(sub, source, lines, parsed, scope=cur_scope, current_type=None)
                else:
                    self._visit(ch, source, lines, parsed, scope=cur_scope, current_type=current_type)
            return

        for ch in node.children:
            self._visit(ch, source, lines, parsed, scope=scope, current_type=current_type)
