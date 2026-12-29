"""Rust Tree-sitter parser adapter."""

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


class RustAdapter:
    """Tree-sitter adapter for Rust source files."""

    def parse(self, rel_path: str, text: str) -> ParsedFile:
        tree, source = parse_tree("rust", text)
        lines = text.splitlines()
        parsed = ParsedFile(rel_path=rel_path, language="rust")
        self._visit_items(tree.root_node, source, lines, parsed, scope=[], current_type=None)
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

    def _visit_items(
        self,
        container: ts.Node,
        source: bytes,
        lines: list[str],
        parsed: ParsedFile,
        *,
        scope: list[str],
        current_type: str | None,
    ) -> None:
        children = container.children
        pending_test_attr = False

        for node in children:
            t = node.type
            if t == "attribute_item":
                txt = node_text(node, source)
                if "test" in txt:
                    pending_test_attr = True
                continue

            is_test = pending_test_attr
            pending_test_attr = False

            if t == "use_declaration":
                arg = node.child_by_field_name("argument")
                raw = node_text(arg, source).strip()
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
            elif t == "mod_item":
                name = node_text(node.child_by_field_name("name"), source).strip()
                if name:
                    qname = "::".join([*scope, name]) if scope else name
                    parsed.symbols.append(
                        SymbolDef(
                            name=name,
                            qualified_name=qname,
                            kind="namespace",
                            signature=first_line_signature(node, source),
                            start_line=node.start_point[0] + 1,
                            end_line=node.end_point[0] + 1,
                            is_test=is_test or name == "tests",
                        )
                    )
                    body = node.child_by_field_name("body")
                    if body is not None:
                        self._visit_items(body, source, lines, parsed, scope=[*scope, name], current_type=None)
            elif t in ("struct_item", "enum_item", "trait_item"):
                name = node_text(node.child_by_field_name("name"), source).strip()
                if not name:
                    continue
                qname = "::".join([*scope, name]) if scope else name
                kind = t.replace("_item", "")
                is_pub = any(ch.type == "visibility_modifier" for ch in node.children)
                parsed.symbols.append(
                    SymbolDef(
                        name=name,
                        qualified_name=qname,
                        kind=kind,
                        signature=first_line_signature(node, source),
                        start_line=node.start_point[0] + 1,
                        end_line=node.end_point[0] + 1,
                        parent_qname="::".join(scope) or None,
                        docstring=extract_leading_comment(lines, node.start_point[0] + 1),
                        visibility="public" if is_pub else "private",
                    )
                )
                if is_pub and not scope:
                    parsed.exports.append(name)
            elif t == "impl_item":
                type_node = node.child_by_field_name("type")
                trait_node = node.child_by_field_name("trait")
                type_name = node_text(type_node, source).strip().split("<", 1)[0]
                if type_name:
                    full_type = "::".join([*scope, type_name]) if scope else type_name
                    if trait_node is not None:
                        trait_name = node_text(trait_node, source).strip().split("<", 1)[0]
                        if trait_name:
                            parsed.edges.append(
                                EdgeRef(
                                    src_qname=full_type,
                                    dst_raw_name=trait_name,
                                    edge_type="implements",
                                    call_line=trait_node.start_point[0] + 1,
                                    confidence="resolved",
                                )
                            )
                    body = node.child_by_field_name("body")
                    if body is not None:
                        self._visit_items(
                            body,
                            source,
                            lines,
                            parsed,
                            scope=[*scope, type_name],
                            current_type=full_type,
                        )
            elif t == "function_item":
                name = node_text(node.child_by_field_name("name"), source).strip()
                if not name:
                    continue
                qname = "::".join([*scope, name]) if scope else name
                is_pub = any(ch.type == "visibility_modifier" for ch in node.children)
                parsed.symbols.append(
                    SymbolDef(
                        name=name,
                        qualified_name=qname,
                        kind="method" if current_type else "function",
                        signature=first_line_signature(node, source),
                        start_line=node.start_point[0] + 1,
                        end_line=node.end_point[0] + 1,
                        parent_qname=current_type,
                        docstring=extract_leading_comment(lines, node.start_point[0] + 1),
                        visibility="public" if is_pub else "private",
                        is_test=is_test or name.startswith("test_"),
                    )
                )
                if is_pub and not scope:
                    parsed.exports.append(name)
                body = node.child_by_field_name("body")
                if body is not None:
                    self._collect_calls(body, source, qname, parsed)
