"""Minimal async JSON-RPC 2.0 LSP client over stdio for clangd and other language servers."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse


def path_to_uri(path: str | Path) -> str:
    return Path(path).resolve().as_uri()


def uri_to_path(uri: str) -> Path:
    parsed = urlparse(uri)
    raw = unquote(parsed.path)
    # Windows file:///C:/... -> C:/...
    if len(raw) >= 3 and raw[0] == "/" and raw[2] == ":":
        raw = raw[1:]
    return Path(raw)


class LspClient:
    """Async stdio JSON-RPC 2.0 client implementing core navigation requests."""

    def __init__(self, command: list[str], root_path: Path) -> None:
        self.command = command
        self.root_path = root_path.resolve()
        self._proc: asyncio.subprocess.Process | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self._next_id = 1
        self._opened_uris: set[str] = set()
        self.last_used: float = time.monotonic()
        self.initialized = False

    @property
    def is_running(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    async def start(self, timeout: float = 15.0) -> None:
        if self.is_running and self.initialized:
            return
        self._proc = await asyncio.create_subprocess_exec(
            *self.command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            cwd=str(self.root_path),
        )
        self._reader_task = asyncio.create_task(self._read_loop())
        await self.request(
            "initialize",
            {
                "processId": None,
                "rootUri": path_to_uri(self.root_path),
                "capabilities": {
                    "textDocument": {
                        "callHierarchy": {"dynamicRegistration": False},
                        "references": {"dynamicRegistration": False},
                        "definition": {"dynamicRegistration": False},
                    }
                },
            },
            timeout=timeout,
        )
        await self.notify("initialized", {})
        self.initialized = True
        self.last_used = time.monotonic()

    async def _send_raw(self, payload: dict[str, Any]) -> None:
        if not self._proc or not self._proc.stdin:
            raise RuntimeError("LSP process is not running.")
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
        self._proc.stdin.write(header + body)
        await self._proc.stdin.drain()

    async def request(self, method: str, params: dict[str, Any], timeout: float = 10.0) -> Any:
        self.last_used = time.monotonic()
        req_id = self._next_id
        self._next_id += 1
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[Any] = loop.create_future()
        self._pending[req_id] = fut
        await self._send_raw({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
        try:
            return await asyncio.wait_for(fut, timeout=timeout)
        finally:
            self._pending.pop(req_id, None)

    async def notify(self, method: str, params: dict[str, Any]) -> None:
        self.last_used = time.monotonic()
        await self._send_raw({"jsonrpc": "2.0", "method": method, "params": params})

    async def _read_loop(self) -> None:
        assert self._proc and self._proc.stdout
        stdout = self._proc.stdout
        try:
            while True:
                content_length = 0
                while True:
                    line = await stdout.readline()
                    if not line:
                        return
                    stripped = line.decode("ascii", errors="ignore").strip()
                    if not stripped:
                        break
                    if stripped.lower().startswith("content-length:"):
                        content_length = int(stripped.split(":", 1)[1].strip())
                if content_length <= 0:
                    continue
                body = await stdout.readexactly(content_length)
                msg = json.loads(body.decode("utf-8", errors="replace"))
                if "id" in msg and ("result" in msg or "error" in msg):
                    fut = self._pending.get(msg["id"])
                    if fut and not fut.done():
                        if "error" in msg:
                            fut.set_exception(RuntimeError(str(msg["error"])))
                        else:
                            fut.set_result(msg.get("result"))
        except (asyncio.CancelledError, asyncio.IncompleteReadError):
            pass
        finally:
            for fut in list(self._pending.values()):
                if not fut.done():
                    fut.set_exception(RuntimeError("LSP connection closed"))
            self._pending.clear()

    async def ensure_open(self, file_path: Path, language_id: str) -> str:
        uri = path_to_uri(file_path)
        if uri not in self._opened_uris:
            text = file_path.read_text(encoding="utf-8", errors="replace")
            await self.notify(
                "textDocument/didOpen",
                {
                    "textDocument": {
                        "uri": uri,
                        "languageId": language_id,
                        "version": 1,
                        "text": text,
                    }
                },
            )
            self._opened_uris.add(uri)
        return uri

    async def incoming_calls(
        self, file_path: Path, language_id: str, line_1: int, col_0: int = 0
    ) -> list[dict[str, Any]]:
        uri = await self.ensure_open(file_path, language_id)
        items = await self.request(
            "textDocument/prepareCallHierarchy",
            {"textDocument": {"uri": uri}, "position": {"line": max(0, line_1 - 1), "character": col_0}},
        )
        if not items:
            return []
        incoming = await self.request("callHierarchy/incomingCalls", {"item": items[0]})
        return incoming or []

    async def references(
        self, file_path: Path, language_id: str, line_1: int, col_0: int = 0
    ) -> list[dict[str, Any]]:
        uri = await self.ensure_open(file_path, language_id)
        res = await self.request(
            "textDocument/references",
            {
                "textDocument": {"uri": uri},
                "position": {"line": max(0, line_1 - 1), "character": col_0},
                "context": {"includeDeclaration": False},
            },
        )
        return res or []

    async def shutdown(self) -> None:
        if self.is_running:
            try:
                await self.request("shutdown", {}, timeout=3.0)
                await self.notify("exit", {})
            except Exception:
                pass
            if self._proc and self._proc.returncode is None:
                self._proc.terminate()
                try:
                    await asyncio.wait_for(self._proc.wait(), timeout=3.0)
                except asyncio.TimeoutError:
                    self._proc.kill()
        if self._reader_task and not self._reader_task.done():
            self._reader_task.cancel()
        self.initialized = False
        self._opened_uris.clear()
