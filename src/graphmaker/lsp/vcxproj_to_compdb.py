"""Generate compile_commands.json from Visual Studio .sln / .vcxproj / .props files."""

from __future__ import annotations

import json
import os
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

_SLN_PROJ_RE = re.compile(
    r'^Project\("\{[^}]+\}"\)\s*=\s*"([^"]+)",\s*"([^"]+\.vcxproj)",\s*"\{([^}]+)\}"',
    re.MULTILINE | re.IGNORECASE,
)
_MACRO_RE = re.compile(r"\$\(([A-Za-z0-9_.-]+)\)")
_COND_EQ_RE = re.compile(r"^\s*'([^']*)'\s*==\s*'([^']*)'\s*$")
_COND_NE_RE = re.compile(r"^\s*'([^']*)'\s*!=\s*'([^']*)'\s*$")

_STD_MAP = {
    "stdcpp14": "/std:c++14",
    "stdcpp17": "/std:c++17",
    "stdcpp20": "/std:c++20",
    "stdcpplatest": "/std:c++latest",
    "stdc11": "/std:c11",
    "stdc17": "/std:c17",
}

_SKIP_PROPS_TOKENS = (
    "$(vctargetspath)",
    "$(userrootdir)",
    "$(qtmsbuild)",
    "microsoft.cpp",
)


def _strip_ns(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _expand_macros(value: str, macros: dict[str, str], unresolved: set[str]) -> str:
    """Iteratively expand MSBuild $(Macro) placeholders up to 5 passes."""
    cur = value
    for _ in range(5):
        if "$(" not in cur:
            break

        def _repl(match: re.Match[str]) -> str:
            key = match.group(1)
            if key in macros:
                return macros[key]
            # Case-insensitive lookup (MSBuild property names are case-insensitive)
            low = key.lower()
            for mk, mv in macros.items():
                if mk.lower() == low:
                    return mv
            env_val = os.environ.get(key)
            if env_val is not None:
                return env_val
            unresolved.add(key)
            return match.group(0)

        nxt = _MACRO_RE.sub(_repl, cur)
        if nxt == cur:
            break
        cur = nxt
    return cur


def _eval_condition(cond: str | None, macros: dict[str, str]) -> bool:
    """Evaluate common MSBuild Condition strings for Configuration/Platform."""
    if not cond or not cond.strip():
        return True
    dummy_unres: set[str] = set()
    expanded = _expand_macros(cond.strip(), macros, dummy_unres)
    m_eq = _COND_EQ_RE.match(expanded)
    if m_eq:
        return m_eq.group(1).strip().lower() == m_eq.group(2).strip().lower()
    m_ne = _COND_NE_RE.match(expanded)
    if m_ne:
        return m_ne.group(1).strip().lower() != m_ne.group(2).strip().lower()
    # Unknown complex MSBuild expression (e.g. Exists(...)) -> allow conservatively
    return True


def _resolve_msbuild_path(base_dir: Path, raw_path: str) -> Path:
    cleaned = raw_path.strip().strip('"').replace("\\", "/")
    p = Path(cleaned)
    if p.is_absolute():
        return p
    return (base_dir / p).resolve()


def _parse_msbuild_xml(
    xml_path: Path,
    macros: dict[str, str],
    visited: set[Path],
    include_dirs: list[str],
    defines: list[str],
    cpp_files: list[str],
    std_holder: list[str],
    forced_includes: list[str],
    unresolved: set[str],
) -> None:
    resolved_xml = xml_path.resolve()
    if resolved_xml in visited or not resolved_xml.is_file():
        return
    visited.add(resolved_xml)

    try:
        root = ET.fromstring(resolved_xml.read_text(encoding="utf-8", errors="replace"))
    except ET.ParseError:
        return

    base_dir = resolved_xml.parent
    local_macros = dict(macros)
    local_macros["MSBuildThisFileDirectory"] = str(base_dir) + os.sep

    def _walk(el: ET.Element) -> None:
        tag = _strip_ns(el.tag)
        if not _eval_condition(el.attrib.get("Condition"), local_macros):
            return

        if tag == "Import":
            proj_attr = el.attrib.get("Project", "").strip()
            low = proj_attr.lower()
            if proj_attr and not any(tok in low for tok in _SKIP_PROPS_TOKENS):
                exp = _expand_macros(proj_attr, local_macros, unresolved)
                if "$(" not in exp:
                    imp_path = _resolve_msbuild_path(base_dir, exp)
                    if imp_path.is_file():
                        _parse_msbuild_xml(
                            imp_path,
                            local_macros,
                            visited,
                            include_dirs,
                            defines,
                            cpp_files,
                            std_holder,
                            forced_includes,
                            unresolved,
                        )
            return

        if tag == "PropertyGroup":
            for child in el:
                if not _eval_condition(child.attrib.get("Condition"), local_macros):
                    continue
                cname = _strip_ns(child.tag)
                val = (child.text or "").strip()
                if val:
                    local_macros[cname] = _expand_macros(val, local_macros, unresolved)
            return

        if tag == "ClCompile":
            inc_attr = el.attrib.get("Include", "").strip()
            if inc_attr:
                exp = _expand_macros(inc_attr, local_macros, unresolved)
                if "$(" not in exp and "*" not in exp:
                    cpp_files.append(str(_resolve_msbuild_path(base_dir, exp)))
            # ItemDefinitionGroup / per-file settings
            for child in el:
                if not _eval_condition(child.attrib.get("Condition"), local_macros):
                    continue
                cname = _strip_ns(child.tag)
                raw = (child.text or "").strip()
                if not raw:
                    continue
                if cname == "AdditionalIncludeDirectories":
                    for part in raw.split(";"):
                        part = part.strip()
                        if not part or part.startswith("%("):
                            continue
                        exp = _expand_macros(part, local_macros, unresolved)
                        if exp and "$(" not in exp:
                            include_dirs.append(str(_resolve_msbuild_path(base_dir, exp)))
                elif cname == "PreprocessorDefinitions":
                    for part in raw.split(";"):
                        part = part.strip()
                        if not part or part.startswith("%("):
                            continue
                        exp = _expand_macros(part, local_macros, unresolved)
                        if exp and "$(" not in exp:
                            defines.append(exp)
                elif cname == "LanguageStandard":
                    std_flag = _STD_MAP.get(raw.lower())
                    if std_flag:
                        std_holder[0] = std_flag
                elif cname == "ForcedIncludeFiles":
                    for part in raw.split(";"):
                        part = part.strip()
                        if part and not part.startswith("%("):
                            exp = _expand_macros(part, local_macros, unresolved)
                            if exp and "$(" not in exp:
                                forced_includes.append(exp)
            return

        for child in el:
            _walk(child)

    _walk(root)
    # Propagate newly discovered properties back to caller macros
    for k, v in local_macros.items():
        if k != "MSBuildThisFileDirectory":
            macros.setdefault(k, v)


def generate_compile_commands(
    repo_root: str | Path,
    output_path: str | Path,
    *,
    sln_path: str | Path | None = None,
    configuration: str = "Debug",
    platform: str = "x64",
    qt_dir: str | None = None,
    extra_macros: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Parse Visual Studio .sln/.vcxproj/.props and write compile_commands.json."""
    root = Path(repo_root).expanduser().resolve()
    out = Path(output_path).expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)

    # Locate .sln or discover all .vcxproj files under repo_root
    vcxproj_list: list[Path] = []
    solution_dir = root

    if sln_path:
        sln = Path(sln_path)
        if not sln.is_absolute():
            sln = (root / sln).resolve()
        if not sln.is_file():
            raise FileNotFoundError(f"Solution file not found: {sln}")
        solution_dir = sln.parent
        sln_text = sln.read_text(encoding="utf-8", errors="replace")
        for m in _SLN_PROJ_RE.finditer(sln_text):
            rel = m.group(2).replace("\\", "/")
            cand = (solution_dir / rel).resolve()
            if cand.is_file():
                vcxproj_list.append(cand)
    else:
        slns = sorted(root.glob("*.sln"))
        if slns:
            return generate_compile_commands(
                root,
                out,
                sln_path=slns[0],
                configuration=configuration,
                platform=platform,
                qt_dir=qt_dir,
                extra_macros=extra_macros,
            )
        vcxproj_list = sorted(root.rglob("*.vcxproj"))

    entries: list[dict[str, Any]] = []
    unresolved_macros: set[str] = set()
    warnings: list[str] = []
    seen_files: set[str] = set()

    effective_qt = qt_dir or os.environ.get("QTDIR") or os.environ.get("QtDir") or ""

    for vcx in vcxproj_list:
        proj_dir = vcx.parent.resolve()
        macros: dict[str, str] = {
            "SolutionDir": str(solution_dir) + os.sep,
            "ProjectDir": str(proj_dir) + os.sep,
            "ProjectName": vcx.stem,
            "Configuration": configuration,
            "Platform": platform,
            "PlatformShortName": "x64" if platform.lower() == "x64" else "x86",
            "IntDir": str(proj_dir / platform / configuration) + os.sep,
            "OutDir": str(solution_dir / "Result" / f"{configuration}.{platform}") + os.sep,
        }
        if effective_qt:
            macros["QTDIR"] = effective_qt
            macros["QtDir"] = effective_qt
            macros["QtInstall"] = effective_qt
        if extra_macros:
            macros.update(extra_macros)

        include_dirs: list[str] = [str(proj_dir)]
        # Common Qt generated header locations (uic/moc)
        for gen_cand in (
            proj_dir / "GeneratedFiles",
            proj_dir / "GeneratedFiles" / configuration,
            proj_dir / platform / configuration / "uic",
            proj_dir / platform / configuration / "qt" / "uic",
        ):
            if gen_cand.is_dir():
                include_dirs.append(str(gen_cand))

        defines: list[str] = ["WIN32", "_WINDOWS"]
        if configuration.lower() == "debug":
            defines.append("_DEBUG")
        else:
            defines.append("NDEBUG")
        if platform.lower() == "x64":
            defines.append("_WIN64")

        cpp_files: list[str] = []
        std_holder = ["/std:c++17"]
        forced_includes: list[str] = []
        visited: set[Path] = set()

        _parse_msbuild_xml(
            vcx,
            macros,
            visited,
            include_dirs,
            defines,
            cpp_files,
            std_holder,
            forced_includes,
            unresolved_macros,
        )

        # Deduplicate while preserving order
        uniq_incs = list(dict.fromkeys(include_dirs))
        uniq_defs = list(dict.fromkeys(defines))
        uniq_fi = list(dict.fromkeys(forced_includes))

        for cpp in cpp_files:
            if cpp in seen_files:
                continue
            seen_files.add(cpp)
            args = ["clang-cl", "--driver-mode=cl", "/c", std_holder[0]]
            for d in uniq_defs:
                args.append(f"/D{d}")
            for inc in uniq_incs:
                args.append(f"/I{inc}")
            for fi in uniq_fi:
                args.append(f"/FI{fi}")
            args.append(cpp)
            entries.append(
                {
                    "directory": str(proj_dir),
                    "file": cpp,
                    "arguments": args,
                }
            )

    if not vcxproj_list:
        warnings.append("No .sln or .vcxproj files found under repository root.")
    if unresolved_macros:
        warnings.append(
            f"Unresolved MSBuild macros ({len(unresolved_macros)}): "
            + ", ".join(sorted(unresolved_macros)[:12])
        )

    out.write_text(json.dumps(entries, indent=2, ensure_ascii=False), encoding="utf-8")
    return {
        "output_path": str(out),
        "configuration": f"{configuration}|{platform}",
        "projects_parsed": len(vcxproj_list),
        "entries_count": len(entries),
        "unresolved_macros": sorted(unresolved_macros),
        "warnings": warnings,
    }
