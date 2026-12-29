"""Registry mapping canonical language keys to their parser adapters."""

from __future__ import annotations

from graphmaker.parsers.base import LanguageAdapter, ParsedFile
from graphmaker.parsers.cpp import CppAdapter
from graphmaker.parsers.csharp import CSharpAdapter
from graphmaker.parsers.go_lang import GoAdapter
from graphmaker.parsers.java_lang import JavaAdapter
from graphmaker.parsers.js_ts import JsTsAdapter
from graphmaker.parsers.python_lang import PythonAdapter
from graphmaker.parsers.qt_ui import QtQrcAdapter, QtUiAdapter
from graphmaker.parsers.rust_lang import RustAdapter
from graphmaker.parsers.vs_project import VsProjectXmlAdapter, VsSlnAdapter

_ADAPTERS: dict[str, LanguageAdapter] = {
    "c": CppAdapter("c"),
    "cpp": CppAdapter("cpp"),
    "qt_ui": QtUiAdapter(),
    "qt_qrc": QtQrcAdapter(),
    "vs_sln": VsSlnAdapter(),
    "vs_vcxproj": VsProjectXmlAdapter("vs_vcxproj"),
    "vs_props": VsProjectXmlAdapter("vs_props"),
    "vs_csproj": VsProjectXmlAdapter("vs_csproj"),
    "python": PythonAdapter(),
    "javascript": JsTsAdapter("javascript"),
    "typescript": JsTsAdapter("typescript"),
    "tsx": JsTsAdapter("tsx"),
    "csharp": CSharpAdapter(),
    "go": GoAdapter(),
    "rust": RustAdapter(),
    "java": JavaAdapter(),
}


def get_adapter(language: str) -> LanguageAdapter | None:
    return _ADAPTERS.get(language)


def parse_source(rel_path: str, language: str, text: str) -> ParsedFile:
    adapter = _ADAPTERS.get(language)
    if adapter is None:
        return ParsedFile(rel_path=rel_path, language=language)
    return adapter.parse(rel_path, text)
