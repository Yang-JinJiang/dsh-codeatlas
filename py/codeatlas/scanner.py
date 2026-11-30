"""文件扫描与忽略规则。

刻意保持零依赖：内部工具经常跑在没网、没 node 的机器上。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

DEFAULT_IGNORES = {
    "node_modules", ".git", ".svn", ".hg", "target", "build", "dist", "out",
    ".idea", ".vscode", ".gradle", ".mvn", "__pycache__", ".venv", "venv",
    "vendor", "bin", "obj", ".next", ".nuxt", "coverage", ".codeatlas",
}

# 语言 -> 扩展名
LANG_EXT = {
    "java": {".java"},
    "kotlin": {".kt"},
    "js": {".js", ".mjs", ".cjs"},
    "ts": {".ts"},
    "vue": {".vue"},
    "tsx": {".tsx", ".jsx"},
    "sql": {".sql"},
    "xml": {".xml"},
    "json": {".json"},
    "config": {".yml", ".yaml", ".properties"},
    "go": {".go"},
    "python": {".py"},
}


@dataclass
class SourceFile:
    path: str          # 绝对路径
    rel: str           # 相对仓库根，正斜杠
    lang: str
    size: int
    text: str = ""

    @property
    def name(self) -> str:
        return Path(self.rel).name

    @property
    def stem(self) -> str:
        return Path(self.rel).stem

    def line_of(self, offset: int) -> int:
        return self.text.count("\n", 0, offset) + 1


class Repo:
    """一个仓库根的扫描结果。"""

    def __init__(self, root: str, ignores: set[str] | None = None) -> None:
        self.root = os.path.abspath(root)
        self.ignores = DEFAULT_IGNORES | (ignores or set())
        self.files: list[SourceFile] = []
        self._by_rel: dict[str, SourceFile] = {}

    def rel(self, path: str) -> str:
        return os.path.relpath(path, self.root).replace("\\", "/")

    def scan(self, max_bytes: int = 2_000_000, load_text: bool = True) -> "Repo":
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = sorted(d for d in dirnames if d not in self.ignores and not d.startswith(".codeatlas"))
            for fn in sorted(filenames):
                ext = os.path.splitext(fn)[1].lower()
                lang = _lang_of(ext)
                if lang is None:
                    continue
                full = os.path.join(dirpath, fn)
                try:
                    size = os.path.getsize(full)
                except OSError:
                    continue
                if size > max_bytes:
                    continue
                sf = SourceFile(path=full, rel=self.rel(full), lang=lang, size=size)
                if load_text:
                    sf.text = _read_text(full)
                self.files.append(sf)
                self._by_rel[sf.rel] = sf
        return self

    def by_lang(self, *langs: str) -> list[SourceFile]:
        want = set(langs)
        return [f for f in self.files if f.lang in want]

    def get(self, rel: str) -> SourceFile | None:
        return self._by_rel.get(rel.replace("\\", "/"))

    def stats(self) -> dict:
        by: dict[str, int] = {}
        for f in self.files:
            by[f.lang] = by.get(f.lang, 0) + 1
        return {"files": len(self.files), "by_lang": dict(sorted(by.items()))}


def _lang_of(ext: str) -> str | None:
    for lang, exts in LANG_EXT.items():
        if ext in exts:
            return lang
    return None


def _read_text(path: str) -> str:
    for enc in ("utf-8", "utf-8-sig", "gb18030", "latin-1"):
        try:
            with open(path, "r", encoding=enc, newline="") as fh:
                return fh.read()
        except (UnicodeDecodeError, LookupError):
            continue
        except OSError:
            return ""
    return ""


def strip_comments(text: str) -> str:
    """去掉 // 与 /* */ 注释，保留行号（用等长空白替换）。

    字符串里的 // 不处理——这是刻意的取舍，宁可漏删也不要把 URL 切坏。
    """
    out: list[str] = []
    i, n = 0, len(text)
    in_line = False
    in_block = False
    in_str = False
    quote = ""
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if in_line:
            if ch == "\n":
                in_line = False
                out.append(ch)
            else:
                out.append(" ")
            i += 1
            continue
        if in_block:
            if ch == "*" and nxt == "/":
                in_block = False
                out.append("  ")
                i += 2
                continue
            out.append("\n" if ch == "\n" else " ")
            i += 1
            continue
        if in_str:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == quote:
                in_str = False
            i += 1
            continue
        if ch == "/" and nxt == "/":
            in_line = True
            out.append("  ")
            i += 2
            continue
        if ch == "/" and nxt == "*":
            in_block = True
            out.append("  ")
            i += 2
            continue
        if ch in "\"'`":
            in_str = True
            quote = ch
            out.append(ch)
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


_ANNOTATION_RE = re.compile(r"@\w+(?:\([^)]*\))?")


def strip_annotations(text: str) -> str:
    return _ANNOTATION_RE.sub(lambda m: " " * len(m.group(0)), text)
