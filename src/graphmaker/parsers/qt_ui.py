"""Qt Designer (.ui) and Qt Resource (.qrc) XML parser adapters."""

from __future__ import annotations

import xml.etree.ElementTree as ET

from graphmaker.parsers.base import EdgeRef, ParsedFile, SymbolDef

_STD_QT_CONTAINERS = frozenset(
    {
        "QWidget",
        "QVBoxLayout",
        "QHBoxLayout",
        "QGridLayout",
        "QFormLayout",
        "QSpacerItem",
        "QFrame",
        "QGroupBox",
        "QLabel",
        "QPushButton",
        "QToolButton",
        "QCheckBox",
        "QRadioButton",
        "QLineEdit",
        "QTextEdit",
        "QPlainTextEdit",
        "QComboBox",
        "QSpinBox",
        "QDoubleSpinBox",
        "QTabWidget",
        "QStackedWidget",
        "QScrollArea",
        "QTableWidget",
        "QTableView",
        "QTreeWidget",
        "QTreeView",
        "QListWidget",
        "QListView",
        "QSplitter",
        "QDialog",
        "QMainWindow",
        "QMenuBar",
        "QMenu",
        "QStatusBar",
        "QToolBar",
    }
)


class QtUiAdapter:
    """Extracts form class, widgets, custom promoted classes, headers, and connections from .ui."""

    def parse(self, rel_path: str, text: str) -> ParsedFile:
        parsed = ParsedFile(rel_path=rel_path, language="qt_ui")
        line_count = max(1, text.count("\n") + 1)
        try:
            root = ET.fromstring(text)
        except ET.ParseError:
            return parsed

        cls_el = root.find("class")
        form_class = (cls_el.text or "").strip() if cls_el is not None else ""
        if not form_class:
            top_w = root.find("widget")
            form_class = top_w.attrib.get("name", "") if top_w is not None else rel_path.rsplit("/", 1)[-1]

        form_qname = f"Ui::{form_class}"
        parsed.symbols.append(
            SymbolDef(
                name=form_class,
                qualified_name=form_qname,
                kind="widget",
                signature=f"Qt Form {form_class} ({rel_path})",
                start_line=1,
                end_line=line_count,
            )
        )
        # Link form to its C++ counterpart class name
        parsed.edges.append(
            EdgeRef(
                src_qname=form_qname,
                dst_raw_name=form_class,
                edge_type="uses_widget",
                call_line=1,
                confidence="inferred",
                extra={"relation": "ui_form_owner"},
            )
        )

        # Custom / promoted widgets -> exact class & header links
        custom_classes: set[str] = set()
        for cw in root.findall("./customwidgets/customwidget"):
            cw_cls = (cw.findtext("class") or "").strip()
            cw_ext = (cw.findtext("extends") or "").strip()
            cw_hdr = (cw.findtext("header") or "").strip()
            if cw_cls:
                custom_classes.add(cw_cls)
                parsed.edges.append(
                    EdgeRef(
                        src_qname=form_qname,
                        dst_raw_name=cw_cls,
                        edge_type="promotes_class",
                        confidence="resolved",
                        extra={"extends": cw_ext, "header": cw_hdr},
                    )
                )
            if cw_hdr:
                parsed.edges.append(
                    EdgeRef(
                        src_qname=None,
                        dst_raw_name=cw_hdr,
                        edge_type="includes",
                        confidence="resolved",
                        extra={"from_customwidget": cw_cls},
                    )
                )

        # All child widgets inside the form (skip duplicating the root form widget)
        top_widget = root.find("widget")
        seen_widget_classes: set[str] = set()
        for widget in root.iter("widget"):
            w_cls = widget.attrib.get("class", "").strip()
            w_name = widget.attrib.get("name", "").strip()
            if w_name and widget is not top_widget:
                parsed.symbols.append(
                    SymbolDef(
                        name=w_name,
                        qualified_name=f"{form_qname}.{w_name}",
                        kind="ui_object",
                        signature=f"{w_cls} {w_name}",
                        start_line=1,
                        end_line=line_count,
                        parent_qname=form_qname,
                        extra={"widget_class": w_cls},
                    )
                )
            if w_cls and w_cls not in seen_widget_classes:
                seen_widget_classes.add(w_cls)
                if w_cls in custom_classes or w_cls not in _STD_QT_CONTAINERS:
                    parsed.edges.append(
                        EdgeRef(
                            src_qname=form_qname,
                            dst_raw_name=w_cls,
                            edge_type="uses_widget",
                            confidence="resolved" if w_cls in custom_classes else "inferred",
                        )
                    )

        # Designer <connections>
        for conn in root.findall("./connections/connection"):
            sender = (conn.findtext("sender") or "").strip()
            signal = (conn.findtext("signal") or "").strip().split("(", 1)[0]
            receiver = (conn.findtext("receiver") or "").strip()
            slot = (conn.findtext("slot") or "").strip().split("(", 1)[0]
            if signal and slot:
                parsed.edges.append(
                    EdgeRef(
                        src_qname=form_qname,
                        dst_raw_name=f"{receiver}::{slot}" if receiver else slot,
                        edge_type="qt_connect",
                        confidence="resolved",
                        extra={"sender": sender, "signal": signal, "receiver": receiver, "slot": slot},
                    )
                )

        # Linked .qrc resources
        for inc in root.findall("./resources/include"):
            loc = inc.attrib.get("location", "").strip()
            if loc:
                parsed.edges.append(
                    EdgeRef(
                        src_qname=None,
                        dst_raw_name=loc,
                        edge_type="includes",
                        confidence="resolved",
                        extra={"kind": "qrc"},
                    )
                )

        return parsed


class QtQrcAdapter:
    """Parses Qt .qrc resource collections."""

    def parse(self, rel_path: str, text: str) -> ParsedFile:
        parsed = ParsedFile(rel_path=rel_path, language="qt_qrc")
        line_count = max(1, text.count("\n") + 1)
        try:
            root = ET.fromstring(text)
        except ET.ParseError:
            return parsed

        qrc_name = rel_path.rsplit("/", 1)[-1]
        parsed.symbols.append(
            SymbolDef(
                name=qrc_name,
                qualified_name=qrc_name,
                kind="resource_bundle",
                signature=f"Qt Resource {qrc_name}",
                start_line=1,
                end_line=line_count,
            )
        )
        for qres in root.findall("qresource"):
            prefix = qres.attrib.get("prefix", "/")
            for f_el in qres.findall("file"):
                fpath = (f_el.text or "").strip()
                alias = f_el.attrib.get("alias", "").strip()
                if not fpath:
                    continue
                res_uri = f":{prefix.rstrip('/')}/{alias or fpath}"
                parsed.symbols.append(
                    SymbolDef(
                        name=alias or fpath.rsplit("/", 1)[-1],
                        qualified_name=res_uri,
                        kind="resource",
                        signature=f"{res_uri} -> {fpath}",
                        start_line=1,
                        end_line=line_count,
                        parent_qname=qrc_name,
                        extra={"path": fpath, "prefix": prefix},
                    )
                )
        return parsed
