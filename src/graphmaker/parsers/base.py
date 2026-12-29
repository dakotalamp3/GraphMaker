"""Common AST extraction data models and language adapter protocol."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(slots=True)
class SymbolDef:
    name: str
    qualified_name: str
    kind: str
    signature: str
    start_line: int
    end_line: int
    parent_qname: str | None = None
    docstring: str = ""
    visibility: str = ""
    is_test: bool = False
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class EdgeRef:
    dst_raw_name: str
    edge_type: str
    src_qname: str | None = None
    call_line: int | None = None
    confidence: str = "inferred"
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class ParsedFile:
    rel_path: str
    language: str
    symbols: list[SymbolDef] = field(default_factory=list)
    edges: list[EdgeRef] = field(default_factory=list)
    exports: list[str] = field(default_factory=list)


class LanguageAdapter(Protocol):
    def parse(self, rel_path: str, text: str) -> ParsedFile: ...
