"""Visual Studio (.sln, .vcxproj, .props) and .NET (.csproj) project parsers."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import PurePosixPath

from graphmaker.parsers.base import EdgeRef, ParsedFile, SymbolDef

_SLN_PROJ_RE = re.compile(
    r'^Project\("\{[^}]+\}"\)\s*=\s*"([^"]+)",\s*"([^"]+)",\s*"\{([^}]+)\}"',
    re.MULTILINE,
)


def _strip_ns(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _norm_rel(base_file: str, target_path: str) -> str:
    cleaned = target_path.strip().replace("\\", "/")
    if not cleaned or "$(" in cleaned:
        return cleaned
    base_dir = PurePosixPath(base_file).parent
    joined = base_dir / cleaned
    parts: list[str] = []
    for p in joined.parts:
        if p == ".":
            continue
        if p == ".." and parts and parts[-1] != "..":
            parts.pop()
        else:
            parts.append(p)
    return "/".join(parts)


class VsSlnAdapter:
    """Parses Visual Studio .sln files into project graph nodes and edges."""

    def parse(self, rel_path: str, text: str) -> ParsedFile:
        parsed = ParsedFile(rel_path=rel_path, language="vs_sln")
        line_count = max(1, text.count("\n") + 1)
        sln_name = rel_path.rsplit("/", 1)[-1]
        parsed.symbols.append(
            SymbolDef(
                name=sln_name,
                qualified_name=sln_name,
                kind="solution",
                signature=f"Solution {sln_name}",
                start_line=1,
                end_line=line_count,
            )
        )
        for m in _SLN_PROJ_RE.finditer(text):
            proj_name, proj_path, proj_guid = m.group(1), m.group(2), m.group(3)
            if not proj_path.lower().endswith((".vcxproj", ".csproj", ".vcproj")):
                continue
            norm_path = _norm_rel(rel_path, proj_path)
            line = text[: m.start()].count("\n") + 1
            parsed.edges.append(
                EdgeRef(
                    src_qname=sln_name,
                    dst_raw_name=norm_path,
                    edge_type="project_ref",
                    call_line=line,
                    confidence="resolved",
                    extra={"project_name": proj_name, "guid": proj_guid},
                )
            )
        return parsed


class VsProjectXmlAdapter:
    """Parses .vcxproj, .props, and .csproj XML files."""

    def __init__(self, language: str) -> None:
        self.language = language

    def parse(self, rel_path: str, text: str) -> ParsedFile:
        parsed = ParsedFile(rel_path=rel_path, language=self.language)
        line_count = max(1, text.count("\n") + 1)
        try:
            root = ET.fromstring(text)
        except ET.ParseError:
            return parsed

        proj_name = PurePosixPath(rel_path).stem
        for el in root.iter():
            tag = _strip_ns(el.tag)
            if tag in ("ProjectName", "AssemblyName", "RootNamespace") and el.text and el.text.strip():
                proj_name = el.text.strip()
                break

        kind = "props" if self.language == "vs_props" else "project"
        parsed.symbols.append(
            SymbolDef(
                name=proj_name,
                qualified_name=proj_name,
                kind=kind,
                signature=f"{kind} {proj_name} ({rel_path})",
                start_line=1,
                end_line=line_count,
            )
        )

        for el in root.iter():
            tag = _strip_ns(el.tag)
            if tag == "Import":
                proj_attr = el.attrib.get("Project", "").strip()
                if proj_attr and proj_attr.lower().endswith(".props"):
                    parsed.edges.append(
                        EdgeRef(
                            src_qname=proj_name,
                            dst_raw_name=_norm_rel(rel_path, proj_attr),
                            edge_type="includes",
                            confidence="resolved",
                            extra={"kind": "msbuild_props"},
                        )
                    )
            elif tag == "ProjectReference":
                inc = el.attrib.get("Include", "").strip()
                if inc:
                    parsed.edges.append(
                        EdgeRef(
                            src_qname=proj_name,
                            dst_raw_name=_norm_rel(rel_path, inc),
                            edge_type="project_ref",
                            confidence="resolved",
                        )
                    )
            elif tag == "PackageReference":
                pkg = el.attrib.get("Include", "").strip()
                if pkg:
                    parsed.edges.append(
                        EdgeRef(
                            src_qname=proj_name,
                            dst_raw_name=pkg,
                            edge_type="imports",
                            confidence="resolved",
                            extra={"version": el.attrib.get("Version", "")},
                        )
                    )
            elif tag in ("ClCompile", "ClInclude", "QtUic", "QtRcc", "QtMoc", "Compile"):
                inc = el.attrib.get("Include", "").strip()
                if inc and "$(" not in inc and "*" not in inc:
                    parsed.edges.append(
                        EdgeRef(
                            src_qname=proj_name,
                            dst_raw_name=_norm_rel(rel_path, inc),
                            edge_type="includes",
                            confidence="resolved",
                            extra={"item_type": tag},
                        )
                    )

        return parsed
