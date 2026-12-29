"""Java Tree-sitter parser adapter."""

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


class JavaAdapter:
    """Tree-sitter adapter for Java source files."""

    def parse(self, rel_path: str, text: str) -> ParsedFile:
        tree, source = parse_tree("java", text)
        lines = text.splitlines()
        parsed = ParsedFile(rel_path=rel_path, language="java")
        pkg = ""
        for ch in tree.root_node.children:
            if ch.type == "package_declaration":
                raw = node_text(ch, source).strip().removeprefix("package").rstrip(";").strip()
                pkg = raw
                break
        scope = [pkg] if pkg else []
        self._visit(tree.root_node, source, lines, parsed, scope=scope, current_type=None)
        return parsed

    def _collect_calls(self, body_node: ts.Node, source: bytes, src_qname: str, parsed: ParsedFile) -> None:
        for desc in iter_descendants(body_node):
            if desc.type == "method_invocation":
                obj = desc.child_by_field_name("object")
                name = desc.child_by_field_name("name")
                mname = node_text(name, source).strip()
                oname = node_text(obj, source).strip() if obj is not None else ""
                target = f"{oname}.{mname}" if (oname and len(oname) <= 40 and "\n" not in oname) else mname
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
            elif desc.type == "object_creation_expression":
                t_node = desc.child_by_field_name("type")
                raw = node_text(t_node, source).strip().split("<", 1)[0]
                if raw:
                    parsed.edges.append(
                        EdgeRef(
                            src_qname=src_qname,
                            dst_raw_name=raw,
                            edge_type="calls",
                            call_line=desc.start_point[0] + 1,
                            confidence="inferred",
                        )
                    )

    def _has_test_annotation(self, node: ts.Node, source: bytes) -> bool:
        for ch in node.children:
            if ch.type == "modifiers":
                txt = node_text(ch, source)
                if "@Test" in txt or "@ParameterizedTest" in txt:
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
        if t == "import_declaration":
            raw = node_text(node, source).strip().removeprefix("import").removeprefix("static").rstrip(";").strip()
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

        if t in ("class_declaration", "interface_declaration", "enum_declaration", "record_declaration"):
            name = node_text(node.child_by_field_name("name"), source).strip()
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
                    parent_qname=current_type,
                    docstring=extract_leading_comment(lines, node.start_point[0] + 1),
                )
            )
            for ch in node.children:
                if ch.type == "superclass":
                    for idn in iter_descendants(ch):
                        if idn.type == "type_identifier":
                            parsed.edges.append(
                                EdgeRef(
                                    src_qname=qname,
                                    dst_raw_name=node_text(idn, source).strip(),
                                    edge_type="inherits",
                                    call_line=idn.start_point[0] + 1,
                                    confidence="resolved",
                                )
                            )
                elif ch.type == "super_interfaces":
                    for idn in iter_descendants(ch):
                        if idn.type == "type_identifier":
                            parsed.edges.append(
                                EdgeRef(
                                    src_qname=qname,
                                    dst_raw_name=node_text(idn, source).strip(),
                                    edge_type="implements",
                                    call_line=idn.start_point[0] + 1,
                                    confidence="resolved",
                                )
                            )
            body = node.child_by_field_name("body")
            if body is not None:
                for ch in body.children:
                    self._visit(ch, source, lines, parsed, scope=[*scope, name], current_type=qname)
            return

        if t in ("method_declaration", "constructor_declaration"):
            name = node_text(node.child_by_field_name("name"), source).strip()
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
                    is_test=self._has_test_annotation(node, source),
                )
            )
            body = node.child_by_field_name("body")
            if body is not None:
                self._collect_calls(body, source, qname, parsed)
            return

        for ch in node.children:
            self._visit(ch, source, lines, parsed, scope=scope, current_type=current_type)
