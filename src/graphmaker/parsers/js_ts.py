"""JavaScript / TypeScript / JSX / TSX Tree-sitter parser adapter."""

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

_JS_TEST_CALLS = frozenset({"test", "it", "describe"})


def _clean_string_literal(raw: str) -> str:
    return raw.strip().strip("\"'`")


def _extract_js_call_target(fn_node: ts.Node | None, source: bytes) -> str:
    if fn_node is None:
        return ""
    if fn_node.type in ("identifier", "member_expression"):
        raw = node_text(fn_node, source).strip()
        if "\n" not in raw and len(raw) <= 80:
            return raw
    return ""


class JsTsAdapter:
    """Tree-sitter adapter for JavaScript, TypeScript, and TSX."""

    def __init__(self, lang_key: str) -> None:
        self.lang_key = lang_key

    def parse(self, rel_path: str, text: str) -> ParsedFile:
        tree, source = parse_tree(self.lang_key, text)
        lines = text.splitlines()
        parsed = ParsedFile(rel_path=rel_path, language=self.lang_key)
        self._visit(tree.root_node, source, lines, parsed, current_class=None, exported=False)
        return parsed

    def _collect_calls(self, body_node: ts.Node, source: bytes, src_qname: str, parsed: ParsedFile) -> None:
        for desc in iter_descendants(body_node):
            if desc.type == "call_expression":
                fn_node = desc.child_by_field_name("function")
                target = _extract_js_call_target(fn_node, source)
                if not target:
                    continue
                if target == "require":
                    args = desc.child_by_field_name("arguments")
                    if args is not None:
                        for ch in args.children:
                            if ch.type == "string":
                                mod = _clean_string_literal(node_text(ch, source))
                                if mod:
                                    parsed.edges.append(
                                        EdgeRef(
                                            src_qname=None,
                                            dst_raw_name=mod,
                                            edge_type="imports",
                                            call_line=desc.start_point[0] + 1,
                                            confidence="resolved",
                                        )
                                    )
                parsed.edges.append(
                    EdgeRef(
                        src_qname=src_qname,
                        dst_raw_name=target,
                        edge_type="calls",
                        call_line=desc.start_point[0] + 1,
                        confidence="inferred",
                    )
                )

    def _visit(
        self,
        node: ts.Node,
        source: bytes,
        lines: list[str],
        parsed: ParsedFile,
        *,
        current_class: str | None,
        exported: bool,
    ) -> None:
        t = node.type

        if t == "import_statement":
            src_node = node.child_by_field_name("source")
            mod = _clean_string_literal(node_text(src_node, source))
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
            return

        if t == "export_statement":
            src_node = node.child_by_field_name("source")
            if src_node is not None:
                mod = _clean_string_literal(node_text(src_node, source))
                if mod:
                    parsed.edges.append(
                        EdgeRef(
                            src_qname=None,
                            dst_raw_name=mod,
                            edge_type="imports",
                            call_line=node.start_point[0] + 1,
                            confidence="resolved",
                            extra={"reexport": True},
                        )
                    )
            for ch in node.children:
                if ch.type not in ("export", "default", ";"):
                    self._visit(ch, source, lines, parsed, current_class=current_class, exported=True)
            return

        if t in ("class_declaration", "abstract_class_declaration", "class"):
            name_node = node.child_by_field_name("name")
            name = node_text(name_node, source).strip()
            if not name:
                return
            parsed.symbols.append(
                SymbolDef(
                    name=name,
                    qualified_name=name,
                    kind="class",
                    signature=first_line_signature(node, source),
                    start_line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    docstring=extract_leading_comment(lines, node.start_point[0] + 1),
                    visibility="public" if exported else "",
                )
            )
            if exported:
                parsed.exports.append(name)
            for ch in node.children:
                if ch.type == "class_heritage":
                    for hch in ch.children:
                        if hch.type == "extends_clause":
                            for idn in iter_descendants(hch):
                                if idn.type in ("identifier", "type_identifier"):
                                    parsed.edges.append(
                                        EdgeRef(
                                            src_qname=name,
                                            dst_raw_name=node_text(idn, source).strip(),
                                            edge_type="inherits",
                                            call_line=idn.start_point[0] + 1,
                                            confidence="resolved",
                                        )
                                    )
                        elif hch.type == "implements_clause":
                            for idn in iter_descendants(hch):
                                if idn.type in ("identifier", "type_identifier"):
                                    parsed.edges.append(
                                        EdgeRef(
                                            src_qname=name,
                                            dst_raw_name=node_text(idn, source).strip(),
                                            edge_type="implements",
                                            call_line=idn.start_point[0] + 1,
                                            confidence="resolved",
                                        )
                                    )
            body = node.child_by_field_name("body")
            if body is not None:
                for ch in body.children:
                    self._visit(ch, source, lines, parsed, current_class=name, exported=False)
            return

        if t in ("interface_declaration", "type_alias_declaration", "enum_declaration"):
            name_node = node.child_by_field_name("name")
            name = node_text(name_node, source).strip()
            if name:
                kind = (
                    "interface"
                    if t == "interface_declaration"
                    else ("enum" if t == "enum_declaration" else "type")
                )
                parsed.symbols.append(
                    SymbolDef(
                        name=name,
                        qualified_name=name,
                        kind=kind,
                        signature=first_line_signature(node, source),
                        start_line=node.start_point[0] + 1,
                        end_line=node.end_point[0] + 1,
                        docstring=extract_leading_comment(lines, node.start_point[0] + 1),
                        visibility="public" if exported else "",
                    )
                )
                if exported:
                    parsed.exports.append(name)
            return

        if t in ("function_declaration", "generator_function_declaration"):
            name_node = node.child_by_field_name("name")
            name = node_text(name_node, source).strip()
            if not name:
                return
            parsed.symbols.append(
                SymbolDef(
                    name=name,
                    qualified_name=name,
                    kind="function",
                    signature=first_line_signature(node, source),
                    start_line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    docstring=extract_leading_comment(lines, node.start_point[0] + 1),
                    visibility="public" if exported else "",
                )
            )
            if exported:
                parsed.exports.append(name)
            body = node.child_by_field_name("body")
            if body is not None:
                self._collect_calls(body, source, name, parsed)
            return

        if t == "method_definition":
            name_node = node.child_by_field_name("name")
            name = node_text(name_node, source).strip()
            if not name:
                return
            qname = f"{current_class}.{name}" if current_class else name
            kind = "constructor" if name == "constructor" else "method"
            parsed.symbols.append(
                SymbolDef(
                    name=name,
                    qualified_name=qname,
                    kind=kind,
                    signature=first_line_signature(node, source),
                    start_line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    parent_qname=current_class,
                    docstring=extract_leading_comment(lines, node.start_point[0] + 1),
                )
            )
            body = node.child_by_field_name("body")
            if body is not None:
                self._collect_calls(body, source, qname, parsed)
            return

        if t in ("lexical_declaration", "variable_declaration"):
            for ch in node.children:
                if ch.type == "variable_declarator":
                    name_node = ch.child_by_field_name("name")
                    val_node = ch.child_by_field_name("value")
                    if name_node is not None and val_node is not None and val_node.type in (
                        "arrow_function",
                        "function_expression",
                        "function",
                    ):
                        name = node_text(name_node, source).strip()
                        if name:
                            parsed.symbols.append(
                                SymbolDef(
                                    name=name,
                                    qualified_name=name,
                                    kind="function",
                                    signature=first_line_signature(ch, source),
                                    start_line=ch.start_point[0] + 1,
                                    end_line=ch.end_point[0] + 1,
                                    docstring=extract_leading_comment(lines, node.start_point[0] + 1),
                                    visibility="public" if exported else "",
                                )
                            )
                            if exported:
                                parsed.exports.append(name)
                            body = val_node.child_by_field_name("body")
                            if body is not None:
                                self._collect_calls(body, source, name, parsed)
            return

        if t == "expression_statement" and node.children and node.children[0].type == "call_expression":
            call_node = node.children[0]
            fn = _extract_js_call_target(call_node.child_by_field_name("function"), source)
            if fn.split(".", 1)[0] in _JS_TEST_CALLS:
                args = call_node.child_by_field_name("arguments")
                label = ""
                if args is not None:
                    for ch in args.children:
                        if ch.type == "string":
                            label = _clean_string_literal(node_text(ch, source))
                            break
                sym_name = f"{fn}:{label}" if label else f"{fn}@L{node.start_point[0] + 1}"
                parsed.symbols.append(
                    SymbolDef(
                        name=sym_name,
                        qualified_name=sym_name,
                        kind="function",
                        signature=first_line_signature(call_node, source),
                        start_line=node.start_point[0] + 1,
                        end_line=node.end_point[0] + 1,
                        is_test=True,
                    )
                )
                self._collect_calls(call_node, source, sym_name, parsed)
                return

        for ch in node.children:
            self._visit(ch, source, lines, parsed, current_class=current_class, exported=False)
