"""Small, request-scoped retrieval from explicitly configured local text files."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import heapq
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
from typing import Any, Iterator


MAX_CONFIGURED_FILES = 128
MAX_SELECTED_FILES = 16
MAX_FILE_BYTES = 256 * 1024
MAX_QUESTION_BYTES = 8 * 1024
MAX_CANDIDATES = 64
_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_ENGLISH_OR_NUMBER_PATTERN = re.compile(r"[A-Za-z0-9]+")
_CJK_PATTERN = re.compile(
    r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
    r"\u3040-\u30ff\u31f0-\u31ff\uac00-\ud7af\uff66-\uff9f]+"
)


class KnowledgeError(ValueError):
    """A safe, classified error from a local knowledge request."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class KnowledgeFile:
    """One configured file, exposed with a relative display path."""

    id: str
    path: str


@dataclass(frozen=True)
class KnowledgePassage:
    """A paragraph and its original line span."""

    path: str
    line_start: int
    line_end: int
    excerpt: str


def _relative_file_path(value: Any) -> tuple[str, ...]:
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError("knowledge file paths must be non-empty relative paths")

    windows_path = PureWindowsPath(value)
    posix_path = PurePosixPath(value)
    raw_parts = re.split(r"[\\/]", value)
    if (
        windows_path.root
        or windows_path.drive
        or posix_path.is_absolute()
        or any(part == ".." for part in raw_parts)
        or any(":" in part for part in raw_parts)
    ):
        raise ValueError("knowledge file paths must stay below the configured root")

    parts = tuple(part for part in raw_parts if part not in {"", "."})
    if not parts or Path(parts[-1]).suffix.casefold() not in {".md", ".txt"}:
        raise ValueError("knowledge files must use .md or .txt")
    return parts


def _terms(value: str) -> frozenset[str]:
    result = {token.casefold() for token in _ENGLISH_OR_NUMBER_PATTERN.findall(value)}
    for match in _CJK_PATTERN.finditer(value):
        run = match.group(0)
        if len(run) == 1:
            result.add(run)
        else:
            result.update(run[index : index + 2] for index in range(len(run) - 1))
    return frozenset(result)


def _paragraphs(text: str) -> Iterator[tuple[int, int, str]]:
    lines: list[str] = []
    start_line = 0

    for line_number, line in enumerate(text.splitlines(), start=1):
        if line.strip():
            if not lines:
                start_line = line_number
            lines.append(line)
        elif lines:
            yield start_line, line_number - 1, "\n".join(lines)
            lines = []

    if lines:
        yield start_line, start_line + len(lines) - 1, "\n".join(lines)


class KnowledgeBase:
    """An allow-list of local text files, read afresh for each search."""

    def __init__(self, root: Path, files: Sequence[KnowledgeFile]) -> None:
        self._root = root
        self.files = tuple(files)
        self._files_by_id = {item.id: item for item in self.files}
        self._parts_by_id = {
            item.id: _relative_file_path(item.path) for item in self.files
        }

    @classmethod
    def from_mapping(cls, raw: Any, *, config_dir: Path) -> KnowledgeBase:
        """Validate a local profile's ``knowledge_base`` mapping."""

        if not isinstance(raw, Mapping) or set(raw) != {"root", "files"}:
            raise ValueError("knowledge_base must contain root and files")

        root_value = raw.get("root")
        if not isinstance(root_value, str) or not root_value.strip():
            raise ValueError("knowledge_base root must be a non-empty path")
        config_path = Path(config_dir).resolve(strict=True)
        configured_root = Path(root_value).expanduser()
        if not configured_root.is_absolute():
            configured_root = config_path / configured_root
        try:
            root = configured_root.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise ValueError("knowledge_base root must be an existing directory") from exc
        if not root.is_dir():
            raise ValueError("knowledge_base root must be an existing directory")

        raw_files = raw.get("files")
        if not isinstance(raw_files, list) or len(raw_files) > MAX_CONFIGURED_FILES:
            raise ValueError("knowledge_base files must be a bounded list")

        files: list[KnowledgeFile] = []
        seen_ids: set[str] = set()
        for item in raw_files:
            if not isinstance(item, Mapping) or set(item) != {"id", "path"}:
                raise ValueError("each knowledge file must contain id and path")
            file_id = item.get("id")
            if not isinstance(file_id, str) or not _ID_PATTERN.fullmatch(file_id):
                raise ValueError("knowledge file IDs must be simple non-empty strings")
            if file_id in seen_ids:
                raise ValueError("knowledge file IDs must be unique")
            seen_ids.add(file_id)

            parts = _relative_file_path(item.get("path"))
            files.append(KnowledgeFile(id=file_id, path=Path(*parts).as_posix()))

        return cls(root, files)

    def _resolve_selected_file(self, file_id: str) -> Path:
        path = self._root.joinpath(*self._parts_by_id[file_id])
        try:
            resolved = path.resolve(strict=True)
            if not resolved.is_relative_to(self._root) or not resolved.is_file():
                raise OSError
            return resolved
        except (OSError, RuntimeError, ValueError) as exc:
            raise KnowledgeError(
                "knowledge_file_unavailable",
                "A selected knowledge file is unavailable or outside the configured root.",
            ) from exc

    def _read_selected_file(self, file_id: str) -> str:
        path = self._resolve_selected_file(file_id)
        try:
            if path.stat().st_size > MAX_FILE_BYTES:
                raise OSError
            with path.open("rb") as source:
                raw = source.read(MAX_FILE_BYTES + 1)
            if len(raw) > MAX_FILE_BYTES:
                raise OSError
            return raw.decode("utf-8")
        except (OSError, UnicodeError, RuntimeError, ValueError) as exc:
            raise KnowledgeError(
                "knowledge_file_unavailable",
                "A selected knowledge file is unreadable or exceeds the size limit.",
            ) from exc

    def search(self, question: str, file_ids: Sequence[str]) -> tuple[KnowledgePassage, ...]:
        """Rank matching paragraphs from selected files with stable tie ordering."""

        if not isinstance(question, str) or not question.strip():
            raise ValueError("knowledge question must be non-empty text")
        try:
            if len(question.encode("utf-8")) > MAX_QUESTION_BYTES:
                raise ValueError("knowledge question exceeds the size limit")
        except UnicodeEncodeError as exc:
            raise ValueError("knowledge question must be valid UTF-8 text") from exc
        if not isinstance(file_ids, Sequence) or isinstance(file_ids, (str, bytes)):
            raise KnowledgeError("knowledge_invalid_files", "Selected knowledge files are invalid.")
        if not file_ids or len(file_ids) > MAX_SELECTED_FILES:
            raise KnowledgeError("knowledge_invalid_files", "Select between one and sixteen knowledge files.")
        if any(not isinstance(file_id, str) or file_id not in self._files_by_id for file_id in file_ids):
            raise KnowledgeError("knowledge_invalid_files", "One or more selected knowledge files are invalid.")
        if len(set(file_ids)) != len(file_ids):
            raise KnowledgeError("knowledge_invalid_files", "Selected knowledge files must be unique.")

        query_terms = _terms(question)
        if not query_terms:
            return ()

        # The heap prefers higher coverage, earlier configured files, and earlier lines.
        best: list[tuple[int, int, int, KnowledgePassage]] = []
        selected = set(file_ids)
        for file_index, file in enumerate(self.files):
            if file.id not in selected:
                continue
            text = self._read_selected_file(file.id)
            for line_start, line_end, excerpt in _paragraphs(text):
                passage_terms = _terms(excerpt)
                matched_terms = len(query_terms & passage_terms)
                if not matched_terms:
                    continue
                passage = KnowledgePassage(
                    path=file.path,
                    line_start=line_start,
                    line_end=line_end,
                    excerpt=excerpt,
                )
                key = (matched_terms, -file_index, -line_start, passage)
                if len(best) < MAX_CANDIDATES:
                    heapq.heappush(best, key)
                elif key[:3] > best[0][:3]:
                    heapq.heapreplace(best, key)
        ranked = sorted(best, key=lambda item: item[:3], reverse=True)
        return tuple(item[3] for item in ranked)


__all__ = [
    "KnowledgeBase",
    "KnowledgeError",
    "KnowledgeFile",
    "KnowledgePassage",
    "MAX_CANDIDATES",
    "MAX_CONFIGURED_FILES",
    "MAX_FILE_BYTES",
    "MAX_SELECTED_FILES",
]
