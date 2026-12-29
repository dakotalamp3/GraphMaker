"""C / C++ / Qt Tree-sitter parser adapter."""

from __future__ import annotations

import re

import tree_sitter as ts

from graphmaker.parsers.base import EdgeRef, ParsedFile, SymbolDef
from graphmaker.parsers.ts_common import (
    extract_leading_comment,
    first_line_signature,
    iter_descendants,
    node_text,
    parse_tree,
)

_QT_CONNECT_RE = re.compile(
    r"connect\s*\([^;]*?&([A-Za-z_][A-Za-z0-9_:]*::[A-Za-z_][A-Za-z0-9_]*)[^;]*?&([A-Za-z_][A-Za-z0-9_:]*::[A-Za-z_][A-Za-z0-9_]*)",
    re.DOTALL,
)
_GTEST_MACROS = frozenset({"TEST", "TEST_F", "TEST_P", "TYPED_TEST", "TEST_CASE", "SCENARIO"})


def _extract_declarator_name(node: ts.Node | None, source: bytes) -> str:
    """Recursively unwrap pointer/reference/function declarators to get symbol name."""
    if node is None:
        return ""
    t = node.type
    if t in (
        "identifier",
        "field_identifier",
        "type_identifier",
        "qualified_identifier",
        "destructor_name",
        "operator_name",
    ):
        return node_text(node, source).strip()
    decl = node.child_by_field_name("declarator")
    if decl is not None:
        return _extract_declarator_name(decl, source)
    for ch in node.children:
        if ch.type in (
            "function_declarator",
            "pointer_declarator",
            "reference_declarator",
            "qualified_identifier",
            "field_identifier",
            "identifier",
            "destructor_name",
        ):
            res = _extract_declarator_name(ch, source)
            if res:
                return res
    return ""


def _extract_call_target(func_node: ts.Node | None, source: bytes) -> str:
    if func_node is None:
        return ""
    t = func_node.type
    if t in ("identifier", "qualified_identifier", "field_identifier"):
        return node_text(func_node, source).strip()
    if t == "field_expression":
        field_node = func_node.child_by_field_name("field")
        arg_node = func_node.child_by_field_name("argument")
        fname = node_text(field_node, source).strip()
        aname = node_text(arg_node, source).strip()
        if aname and len(aname) <= 40 and "\n" not in aname and "(" not in aname:
            return f"{aname}.{fname}" if fname else aname
        return fname
    if t == "template_function":
        name_node = func_node.child_by_field_name("name")
        return node_text(name_node, source).strip()
    raw = node_text(func_node, source).strip()
    if "\n" not in raw and len(raw) <= 80:
        return raw
    return ""


def _has_function_declarator(node: ts.Node) -> bool:
    for ch in iter_descendants(node):
        if ch.type == "function_declarator":
            return True
    return False


class CppAdapter:
    """Tree-sitter adapter for C, C++, and Qt constructs."""

    def __init__(self, lang_key: str = "cpp") -> None:
        self.lang_key = lang_key

    def parse(self, rel_path: str, text: str) -> ParsedFile:
        tree, source = parse_tree(self.lang_key, text)
        lines = text.splitlines()
        parsed = ParsedFile(rel_path=rel_path, language=self.lang_key)

        self._visit(tree.root_node, source, lines, parsed, scope=[], current_class=None, visibility="public")
        return parsed

    def _qualify(self, scope: list[str], name: str) -> str:
        if not scope:
            return name
        if "::" in name:
            # Avoid double-prefixing if already qualified with current namespace
            prefix = "::".join(scope)
            if name.startswith(prefix + "::"):
                return name
        return "::".join([*scope, name])

    def _collect_calls(
        self,
        body_node: ts.Node,
        source: bytes,
        src_qname: str,
        parsed: ParsedFile,
    ) -> None:
        for desc in iter_descendants(body_node):
            if desc.type == "call_expression":
                fn_node = desc.child_by_field_name("function")
                target = _extract_call_target(fn_node, source)
                if not target:
                    continue
                line = desc.start_point[0] + 1
                parsed.edges.append(
                    EdgeRef(
                        src_qname=src_qname,
                        dst_raw_name=target,
                        edge_type="calls",
                        call_line=line,
                        confidence="inferred",
                    )
                )
                # Detect Qt5 connect(&Sender::sig, ..., &Receiver::slot)
                if target == "connect" or target.endswith(("::connect", ".connect")):
                    call_src = node_text(desc, source)
                    m = _QT_CONNECT_RE.search(call_src)
                    if m:
                        sig_ref, slot_ref = m.group(1), m.group(2)
                        parsed.edges.append(
                            EdgeRef(
                                src_qname=src_qname,
                                dst_raw_name=sig_ref,
                                edge_type="qt_connect",
                                call_line=line,
                                confidence="resolved",
                                extra={"role": "signal", "slot": slot_ref},
                            )
                        )
                        parsed.edges.append(
                            EdgeRef(
                                src_qname=src_qname,
                                dst_raw_name=slot_ref,
                                edge_type="qt_connect",
                                call_line=line,
                                confidence="resolved",
                                extra={"role": "slot", "signal": sig_ref},
                            )
                        )

    def _visit(
        self,
        node: ts.Node,
        source: bytes,
        lines: list[str],
        parsed: ParsedFile,
        *,
        scope: list[str],
        current_class: str | None,
        visibility: str,
    ) -> None:
        t = node.type

        if t == "preproc_include":
            path_node = node.child_by_field_name("path")
            raw_inc = node_text(path_node, source).strip()
            if raw_inc:
                is_sys = raw_inc.startswith("<")
                cleaned = raw_inc.strip('<>" ')
                parsed.edges.append(
                    EdgeRef(
                        src_qname=None,
                        dst_raw_name=cleaned,
                        edge_type="includes",
                        call_line=node.start_point[0] + 1,
                        confidence="resolved",
                        extra={"system": is_sys},
                    )
                )
            return

        if t == "namespace_definition":
            name_node = node.child_by_field_name("name")
            ns_name = node_text(name_node, source).strip()
            new_scope = [*scope, ns_name] if ns_name else scope
            if ns_name:
                qname = "::".join(new_scope)
                parsed.symbols.append(
                    SymbolDef(
                        name=ns_name,
                        qualified_name=qname,
                        kind="namespace",
                        signature=f"namespace {ns_name}",
                        start_line=node.start_point[0] + 1,
                        end_line=node.end_point[0] + 1,
                        parent_qname="::".join(scope) or None,
                    )
                )
            body = node.child_by_field_name("body")
            if body is not None:
                for ch in body.children:
                    self._visit(ch, source, lines, parsed, scope=new_scope, current_class=None, visibility="public")
            return

        if t in ("class_specifier", "struct_specifier"):
            body = node.child_by_field_name("body")
            if body is None:
                # Forward declaration, e.g., `class Foo;`
                return
            name_node = node.child_by_field_name("name")
            cls_name = node_text(name_node, source).strip()
            if not cls_name:
                return
            qname = self._qualify(scope, cls_name)
            kind = "struct" if t == "struct_specifier" else "class"
            body_text = node_text(body, source)
            is_qobject = "Q_OBJECT" in body_text or "Q_GADGET" in body_text
            parsed.symbols.append(
                SymbolDef(
                    name=cls_name.split("::")[-1],
                    qualified_name=qname,
                    kind=kind,
                    signature=first_line_signature(node, source),
                    start_line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    parent_qname="::".join(scope) or None,
                    docstring=extract_leading_comment(lines, node.start_point[0] + 1),
                    extra={"q_object": is_qobject} if is_qobject else {},
                )
            )
            # Base classes -> inherits edges
            for ch in node.children:
                if ch.type == "base_class_clause":
                    for bch in iter_descendants(ch):
                        if bch.type in ("type_identifier", "qualified_identifier"):
                            base_name = node_text(bch, source).strip()
                            if base_name and base_name not in ("public", "private", "protected", "virtual"):
                                parsed.edges.append(
                                    EdgeRef(
                                        src_qname=qname,
                                        dst_raw_name=base_name,
                                        edge_type="inherits",
                                        call_line=bch.start_point[0] + 1,
                                        confidence="resolved",
                                    )
                                )
            # Walk class body tracking visibility + Qt signals:/slots:
            cur_vis = "public" if kind == "struct" else "private"
            qt_section: str | None = None  # "signal" | "slot" | None
            cls_scope = [*scope, cls_name]
            for ch in body.children:
                if ch.type == ":":
                    continue
                if ch.type == "access_specifier":
                    spec_txt = node_text(ch, source).strip().rstrip(":").lower()
                    if "signal" in spec_txt:
                        qt_section = "signal"
                        cur_vis = "public"
                    elif "slot" in spec_txt:
                        qt_section = "slot"
                        for v in ("public", "protected", "private"):
                            if v in spec_txt:
                                cur_vis = v
                                break
                    else:
                        qt_section = None
                        cur_vis = spec_txt
                    continue
                # Handle Qt `signals:` / `Q_SIGNALS:` / `slots:` / `Q_SLOTS:` (parsed as ERROR or identifier)
                raw_ch = node_text(ch, source).strip().rstrip(":").strip()
                if raw_ch in ("signals", "Q_SIGNALS"):
                    qt_section = "signal"
                    cur_vis = "public"
                    continue
                if raw_ch in ("slots", "Q_SLOTS") or re.match(
                    r"^(?:public|protected|private)\s+(?:slots|Q_SLOTS)$", raw_ch
                ):
                    qt_section = "slot"
                    continue

                self._visit_class_member(
                    ch,
                    source,
                    lines,
                    parsed,
                    cls_scope=cls_scope,
                    cls_qname=qname,
                    visibility=cur_vis,
                    qt_section=qt_section,
                )
            return

        if t == "enum_specifier":
            name_node = node.child_by_field_name("name")
            ename = node_text(name_node, source).strip()
            if ename and node.child_by_field_name("body") is not None:
                qname = self._qualify(scope, ename)
                parsed.symbols.append(
                    SymbolDef(
                        name=ename.split("::")[-1],
                        qualified_name=qname,
                        kind="enum",
                        signature=first_line_signature(node, source),
                        start_line=node.start_point[0] + 1,
                        end_line=node.end_point[0] + 1,
                        parent_qname="::".join(scope) or None,
                    )
                )
            return

        if t == "function_definition":
            decl = node.child_by_field_name("declarator")
            raw_name = _extract_declarator_name(decl, source)
            if not raw_name:
                return
            # Handle GoogleTest / Catch2 macro functions like TEST(Suite, Case)
            short_name = raw_name.split("::")[-1]
            is_test = short_name in _GTEST_MACROS or short_name.lower().startswith("test")
            if short_name in _GTEST_MACROS:
                sig = first_line_signature(node, source)
                m = re.search(r"\(\s*([A-Za-z0-9_]+)\s*(?:,\s*([A-Za-z0-9_]+))?", sig)
                if m:
                    raw_name = f"{m.group(1)}.{m.group(2)}" if m.group(2) else m.group(1)
                    short_name = raw_name
                    is_test = True

            qname = self._qualify(scope, raw_name)
            parent_q = current_class
            if "::" in raw_name and parent_q is None:
                parent_q = self._qualify(scope, raw_name.rsplit("::", 1)[0])
            kind = "method" if (current_class or "::" in raw_name) else "function"
            parsed.symbols.append(
                SymbolDef(
                    name=short_name,
                    qualified_name=qname,
                    kind=kind,
                    signature=first_line_signature(node, source),
                    start_line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    parent_qname=parent_q,
                    docstring=extract_leading_comment(lines, node.start_point[0] + 1),
                    visibility=visibility if current_class else "",
                    is_test=is_test,
                )
            )
            body = node.child_by_field_name("body")
            if body is not None:
                self._collect_calls(body, source, qname, parsed)
            return

        if t == "template_declaration":
            for ch in node.children:
                if ch.type not in ("template", "template_parameter_list"):
                    self._visit(
                        ch,
                        source,
                        lines,
                        parsed,
                        scope=scope,
                        current_class=current_class,
                        visibility=visibility,
                    )
            return

        # Default: descend into top-level / linkage / preproc containers
        for ch in node.children:
            self._visit(
                ch,
                source,
                lines,
                parsed,
                scope=scope,
                current_class=current_class,
                visibility=visibility,
            )

    def _visit_class_member(
        self,
        node: ts.Node,
        source: bytes,
        lines: list[str],
        parsed: ParsedFile,
        *,
        cls_scope: list[str],
        cls_qname: str,
        visibility: str,
        qt_section: str | None,
    ) -> None:
        t = node.type
        if t in ("class_specifier", "struct_specifier", "enum_specifier", "template_declaration"):
            self._visit(node, source, lines, parsed, scope=cls_scope, current_class=cls_qname, visibility=visibility)
            return

        if t == "function_definition":
            decl = node.child_by_field_name("declarator")
            raw_name = _extract_declarator_name(decl, source)
            if not raw_name:
                return
            short = raw_name.split("::")[-1]
            qname = self._qualify(cls_scope, short)
            kind = qt_section or ("constructor" if short == cls_scope[-1] else "method")
            parsed.symbols.append(
                SymbolDef(
                    name=short,
                    qualified_name=qname,
                    kind=kind,
                    signature=first_line_signature(node, source),
                    start_line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    parent_qname=cls_qname,
                    docstring=extract_leading_comment(lines, node.start_point[0] + 1),
                    visibility=visibility,
                    is_test=(qt_section == "slot" and short.lower().startswith("test")),
                )
            )
            body = node.child_by_field_name("body")
            if body is not None:
                self._collect_calls(body, source, qname, parsed)
            return

        if t in ("field_declaration", "declaration") and _has_function_declarator(node):
            decl = node.child_by_field_name("declarator")
            raw_name = _extract_declarator_name(decl, source)
            if not raw_name:
                return
            short = raw_name.split("::")[-1]
            qname = self._qualify(cls_scope, short)
            kind = qt_section or ("constructor" if short == cls_scope[-1] else "method")
            parsed.symbols.append(
                SymbolDef(
                    name=short,
                    qualified_name=qname,
                    kind=kind,
                    signature=first_line_signature(node, source),
                    start_line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    parent_qname=cls_qname,
                    docstring=extract_leading_comment(lines, node.start_point[0] + 1),
                    visibility=visibility,
                    is_test=(qt_section == "slot" and short.lower().startswith("test")),
                    extra={"declaration_only": True},
                )
            )
            return

        # Handle Qt `signals:` / `slots:` parsed as labeled_statement wrapping a declaration
        if t == "labeled_statement":
            label_node = node.child_by_field_name("label")
            label = node_text(label_node, source).strip().lower()
            next_qt = "signal" if "signal" in label else ("slot" if "slot" in label else qt_section)
            for ch in node.children:
                if ch is not label_node and ch.type != ":":
                    self._visit_class_member(
                        ch,
                        source,
                        lines,
                        parsed,
                        cls_scope=cls_scope,
                        cls_qname=cls_qname,
                        visibility=visibility,
                        qt_section=next_qt,
                    )
