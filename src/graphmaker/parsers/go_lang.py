"""Go Tree-sitter parser adapter."""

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


def _receiver_type_name(node: ts.Node | None, source: bytes) -> str:
    if node is None:
        return ""
    for ch in iter_descendants(node):
        if ch.type == "type_identifier":
            return node_text(ch, source).strip()
    return ""


class GoAdapter:
    """Tree-sitter adapter for Go source files."""

    def parse(self, rel_path: str, text: str) -> ParsedFile:
        tree, source = parse_tree("go", text)
        lines = text.splitlines()
        parsed = ParsedFile(rel_path=rel_path, language="go")
        pkg_name = ""

        for node in tree.root_node.children:
            t = node.type
            if t == "package_clause":
                for ch in node.children:
                    if ch.type == "package_identifier":
                        pkg_name = node_text(ch, source).strip()
                        break
            elif t == "import_declaration":
                for ch in iter_descendants(node):
                    if ch.type == "import_spec":
                        path_node = ch.child_by_field_name("path")
                        imp = node_text(path_node, source).strip().strip('"')
                        if imp:
                            parsed.edges.append(
                                EdgeRef(
                                    src_qname=None,
                                    dst_raw_name=imp,
                                    edge_type="imports",
                                    call_line=ch.start_point[0] + 1,
                                    confidence="resolved",
                                )
                            )
            elif t == "type_declaration":
                for spec in node.children:
                    if spec.type == "type_spec":
                        name = node_text(spec.child_by_field_name("name"), source).strip()
                        type_node = spec.child_by_field_name("type")
                        if not name:
                            continue
                        kind = "type"
                        if type_node is not None:
                            if type_node.type == "struct_type":
                                kind = "struct"
                            elif type_node.type == "interface_type":
                                kind = "interface"
                        qname = f"{pkg_name}.{name}" if pkg_name else name
                        parsed.symbols.append(
                            SymbolDef(
                                name=name,
                                qualified_name=qname,
                                kind=kind,
                                signature=first_line_signature(spec, source),
                                start_line=spec.start_point[0] + 1,
                                end_line=spec.end_point[0] + 1,
                                docstring=extract_leading_comment(lines, node.start_point[0] + 1),
                                visibility="public" if name[0].isupper() else "private",
                            )
                        )
                        if name[0].isupper():
                            parsed.exports.append(name)
            elif t == "function_declaration":
                name = node_text(node.child_by_field_name("name"), source).strip()
                if not name:
                    continue
                qname = f"{pkg_name}.{name}" if pkg_name else name
                parsed.symbols.append(
                    SymbolDef(
                        name=name,
                        qualified_name=qname,
                        kind="function",
                        signature=first_line_signature(node, source),
                        start_line=node.start_point[0] + 1,
                        end_line=node.end_point[0] + 1,
                        docstring=extract_leading_comment(lines, node.start_point[0] + 1),
                        visibility="public" if name[0].isupper() else "private",
                        is_test=name.startswith(("Test", "Benchmark", "Fuzz")),
                    )
                )
                if name[0].isupper():
                    parsed.exports.append(name)
                body = node.child_by_field_name("body")
                if body is not None:
                    self._collect_calls(body, source, qname, parsed)
            elif t == "method_declaration":
                name = node_text(node.child_by_field_name("name"), source).strip()
                recv = _receiver_type_name(node.child_by_field_name("receiver"), source)
                if not name:
                    continue
                parent_q = f"{pkg_name}.{recv}" if (pkg_name and recv) else (recv or None)
                qname = f"{parent_q}.{name}" if parent_q else name
                parsed.symbols.append(
                    SymbolDef(
                        name=name,
                        qualified_name=qname,
                        kind="method",
                        signature=first_line_signature(node, source),
                        start_line=node.start_point[0] + 1,
                        end_line=node.end_point[0] + 1,
                        parent_qname=parent_q,
                        docstring=extract_leading_comment(lines, node.start_point[0] + 1),
                        visibility="public" if name[0].isupper() else "private",
                    )
                )
                body = node.child_by_field_name("body")
                if body is not None:
                    self._collect_calls(body, source, qname, parsed)

        return parsed

    def _collect_calls(self, body_node: ts.Node, source: bytes, src_qname: str, parsed: ParsedFile) -> None:
        for desc in iter_descendants(body_node):
            if desc.type == "call_expression":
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
