"""Shared offline Tree-sitter loader and AST traversal utilities."""

from __future__ import annotations

from functools import lru_cache
from typing import Iterator

import tree_sitter as ts
import tree_sitter_c
import tree_sitter_c_sharp
import tree_sitter_cpp
import tree_sitter_go
import tree_sitter_java
import tree_sitter_javascript
import tree_sitter_python
import tree_sitter_rust
import tree_sitter_typescript


@lru_cache(maxsize=16)
def get_language(lang_key: str) -> ts.Language:
    """Return compiled offline tree-sitter Language object for a canonical key."""
    if lang_key == "c":
        return ts.Language(tree_sitter_c.language())
    if lang_key == "cpp":
        return ts.Language(tree_sitter_cpp.language())
    if lang_key == "python":
        return ts.Language(tree_sitter_python.language())
    if lang_key == "javascript":
        return ts.Language(tree_sitter_javascript.language())
    if lang_key == "typescript":
        return ts.Language(tree_sitter_typescript.language_typescript())
    if lang_key == "tsx":
        return ts.Language(tree_sitter_typescript.language_tsx())
    if lang_key == "csharp":
        return ts.Language(tree_sitter_c_sharp.language())
    if lang_key == "go":
        return ts.Language(tree_sitter_go.language())
    if lang_key == "rust":
        return ts.Language(tree_sitter_rust.language())
    if lang_key == "java":
        return ts.Language(tree_sitter_java.language())
    raise ValueError(f"Unsupported tree-sitter language: {lang_key}")


def parse_tree(lang_key: str, text: str) -> tuple[ts.Tree, bytes]:
    """Parse source text into a tree-sitter Tree and UTF-8 bytes."""
    parser = ts.Parser(get_language(lang_key))
    source = text.encode("utf-8", errors="replace")
    return parser.parse(source), source


def node_text(node: ts.Node | None, source: bytes) -> str:
    if node is None:
        return ""
    return source[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def first_line_signature(node: ts.Node, source: bytes, max_len: int = 200) -> str:
    """Extract a clean single-line signature from the header of a definition node."""
    raw = node_text(node, source)
    # Trim body after '{' or ':' (for Python) when present on the first lines
    lines = raw.splitlines()
    if not lines:
        return ""
    acc: list[str] = []
    for line in lines[:4]:
        s = line.strip()
        if not s:
            continue
        if "{" in s:
            before = s.split("{", 1)[0].strip()
            if before:
                acc.append(before)
            break
        acc.append(s)
        if s.endswith((";", ")", ":")):
            break
    sig = " ".join(acc).strip()
    if len(sig) > max_len:
        sig = sig[: max_len - 3] + "..."
    return sig


def extract_leading_comment(lines: list[str], start_line_1: int) -> str:
    """Collect contiguous comment lines immediately above a 1-indexed start line."""
    idx = start_line_1 - 2
    collected: list[str] = []
    while idx >= 0 and len(collected) < 6:
        s = lines[idx].strip()
        if s.startswith(("//", "#", "/*", "*", "///", "/**")):
            cleaned = s.lstrip("/#* ").rstrip("*/ ").strip()
            if cleaned:
                collected.append(cleaned)
            idx -= 1
        elif not s:
            break
        else:
            break
    collected.reverse()
    return " ".join(collected)[:300]


def iter_descendants(node: ts.Node) -> Iterator[ts.Node]:
    """Depth-first iterative traversal over all descendant nodes."""
    stack = [node]
    while stack:
        cur = stack.pop()
        yield cur
        children = cur.children
        for child in reversed(children):
            stack.append(child)
