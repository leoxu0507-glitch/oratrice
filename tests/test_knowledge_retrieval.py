from __future__ import annotations

from pathlib import Path
import sys

import pytest

from core.knowledge import (
    MAX_CANDIDATES,
    MAX_FILE_BYTES,
    KnowledgeBase,
    KnowledgeError,
)


def _knowledge_base(tmp_path: Path, files: list[tuple[str, str, str]]) -> KnowledgeBase:
    root = tmp_path / "knowledge"
    root.mkdir(exist_ok=True)
    configured_files = []
    for file_id, relative_path, content in files:
        path = root / Path(relative_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        configured_files.append({"id": file_id, "path": relative_path})
    return KnowledgeBase.from_mapping(
        {"root": "knowledge", "files": configured_files},
        config_dir=tmp_path,
    )


def test_search_reads_only_selected_files_and_preserves_cjk_line_sources(tmp_path: Path) -> None:
    knowledge = _knowledge_base(
        tmp_path,
        [
            (
                "blue",
                "甲组/交接.md",
                "# 蓝桦项目\n\n蓝桦项目的验收窗口为 17 分钟。\n第二行补充说明。\n",
            ),
            ("white", "乙组/交接.md", "白栎项目的验收窗口为 29 分钟。\n"),
        ],
    )

    passages = knowledge.search("蓝桦项目的验收窗口是多少？", ["blue"])

    assert {passage.path for passage in passages} == {"甲组/交接.md"}
    assert passages[0].path == "甲组/交接.md"
    assert passages[0].line_start == 3
    assert passages[0].line_end == 4
    assert passages[0].excerpt == "蓝桦项目的验收窗口为 17 分钟。\n第二行补充说明。"


def test_search_uses_english_words_and_numbers_and_reloads_changes(tmp_path: Path) -> None:
    knowledge = _knowledge_base(
        tmp_path,
        [("notes", "handoff.txt", "Build 42 uses cache mode alpha.\n")],
    )

    assert knowledge.search("build 42 alpha", ["notes"])[0].line_start == 1
    (tmp_path / "knowledge" / "handoff.txt").write_text(
        "Build 42 uses cache mode beta.\n", encoding="utf-8"
    )

    assert knowledge.search("build 42 beta", ["notes"])[0].excerpt.endswith("beta.")
    assert knowledge.search("alpha", ["notes"]) == ()


def test_unknown_and_duplicate_selected_ids_have_stable_error_code(tmp_path: Path) -> None:
    knowledge = _knowledge_base(tmp_path, [("one", "one.md", "alpha\n")])

    for ids in (["missing"], ["one", "one"], []):
        with pytest.raises(KnowledgeError) as error:
            knowledge.search("alpha", ids)
        assert error.value.code == "knowledge_invalid_files"


@pytest.mark.parametrize("relative_path", ["../outside.md", "/outside.md", "C:\\outside.md", r"\outside.md"])
def test_configuration_rejects_absolute_or_escaping_file_paths(
    tmp_path: Path, relative_path: str
) -> None:
    (tmp_path / "knowledge").mkdir()

    with pytest.raises(ValueError):
        KnowledgeBase.from_mapping(
            {"root": "knowledge", "files": [{"id": "bad", "path": relative_path}]},
            config_dir=tmp_path,
        )


def test_configuration_rejects_duplicate_ids(tmp_path: Path) -> None:
    (tmp_path / "knowledge").mkdir()

    with pytest.raises(ValueError):
        KnowledgeBase.from_mapping(
            {
                "root": "knowledge",
                "files": [
                    {"id": "same", "path": "one.md"},
                    {"id": "same", "path": "two.md"},
                ],
            },
            config_dir=tmp_path,
        )


def test_search_rejects_file_that_resolves_outside_root(tmp_path: Path) -> None:
    root = tmp_path / "knowledge"
    root.mkdir()
    knowledge = KnowledgeBase.from_mapping({
        "root": "knowledge", "files": [{"id": "linked", "path": "linked/notes.md"}],
    }, config_dir=tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "notes.md").write_text("example text\n", encoding="utf-8")
    link = root / "linked"
    if sys.platform == "win32":
        from _winapi import CreateJunction
        try:
            CreateJunction(str(outside), str(link))
        except PermissionError:
            pytest.skip("The host denied creation of a Windows directory junction.")
    else:
        link.symlink_to(outside, target_is_directory=True)

    with pytest.raises(KnowledgeError) as error:
        knowledge.search("example", ["linked"])
    assert error.value.code == "knowledge_file_unavailable"
    assert "example text" not in str(error.value)


def test_search_checks_resolved_containment_before_reading(tmp_path: Path, monkeypatch) -> None:
    knowledge = _knowledge_base(tmp_path, [("notes", "notes.md", "inside\n")])
    outside = tmp_path / "outside.md"
    outside.write_text("outside content\n", encoding="utf-8")
    original_resolve = Path.resolve

    def resolve(path, *args, **kwargs):
        if path.name == "notes.md":
            return outside
        return original_resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve)
    with pytest.raises(KnowledgeError, match="outside the configured root"):
        knowledge.search("outside", ["notes"])


@pytest.mark.parametrize("kind", ["oversized", "invalid_utf8"])
def test_unreadable_selected_files_have_safe_error_code(tmp_path: Path, kind: str) -> None:
    knowledge = _knowledge_base(tmp_path, [("notes", "notes.txt", "initial\n")])
    path = tmp_path / "knowledge" / "notes.txt"
    if kind == "oversized":
        path.write_bytes(b"x" * (MAX_FILE_BYTES + 1))
    else:
        path.write_bytes(b"\xff\xfe")

    with pytest.raises(KnowledgeError) as error:
        knowledge.search("initial", ["notes"])
    assert error.value.code == "knowledge_file_unavailable"
    assert "initial" not in str(error.value)


def test_search_returns_a_bounded_stable_number_of_candidates(tmp_path: Path) -> None:
    content = "\n\n".join(f"alpha entry {index}" for index in range(MAX_CANDIDATES + 10))
    knowledge = _knowledge_base(tmp_path, [("notes", "many.md", content)])

    passages = knowledge.search("alpha", ["notes"])

    assert len(passages) == MAX_CANDIDATES
    assert passages[0].line_start == 1
    assert passages[-1].line_start == (MAX_CANDIDATES - 1) * 2 + 1
