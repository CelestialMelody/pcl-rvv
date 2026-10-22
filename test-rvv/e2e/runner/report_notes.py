"""Read the authored caveats that a report prints.

Report prose is data, not code: the sentences below a table are claims about what a
measurement covers, and they change when the measurement changes. Keeping them in
the renderer means every wording tweak is a code change, and a translation becomes a
second copy of the code.

A note file is plain text so it diffs and greps like documentation:

    # Comments and blank lines are ignored.
    board: One collection; {pairs} measurements per side per frame.
    A continuation line (indented) extends the note above it.
    qemu: This note only applies to the emulator run.

A note may use ``{name}`` placeholders filled from the values passed by the caller,
so a count that changes per run does not need a second sentence.

Language is carried by the file name (``bench-notes.en.txt``, ``bench-notes.zh.txt``),
matching how this repository mirrors documents.
"""

from __future__ import annotations

from pathlib import Path
from typing import Mapping

ROLES = ("board", "qemu")
COMMENT_PREFIX = "#"


def note_file(directory: Path | str, lang: str = "en") -> Path:
    """Return the note path for one language, e.g. ``bench-notes.en.txt``."""

    return Path(directory) / f"bench-notes.{lang}.txt"


def read_notes(path: Path | str, *, role: str | None = None,
               values: Mapping[str, object] | None = None) -> list[str]:
    """Parse one note file and fill its placeholders.

    Missing files yield no notes: a report without authored caveats is honest, while
    inventing a default sentence in code is the problem this module removes.
    """

    candidate = Path(path)
    if not candidate.is_file():
        return []
    logical: list[tuple[str | None, str]] = []
    for line in candidate.read_text(encoding="utf-8").splitlines():
        if line.strip() and line[:1].isspace() and logical:
            text = line.strip()
            tag, separator, rest = text.partition(":")
            if separator and tag in ROLES and rest.strip():
                text = rest.strip()
            logical[-1] = (logical[-1][0], f"{logical[-1][1]} {text}")
            continue
        stripped = line.strip()
        if not stripped or stripped.startswith(COMMENT_PREFIX):
            continue
        tag, separator, rest = stripped.partition(":")
        if separator and tag in ROLES and rest.strip():
            logical.append((tag, rest.strip()))
        else:
            logical.append((None, stripped))

    filled = []
    for tag, text in logical:
        if role is not None and tag not in (None, role):
            continue
        try:
            filled.append(text.format(**(values or {})))
        except (KeyError, IndexError, ValueError) as error:
            raise ValueError(f"{candidate}: cannot fill note {text!r}: {error}") from error
    return filled


def read_notes_for_language(directory: Path | str, *, lang: str = "en",
                            role: str | None = None,
                            values: Mapping[str, object] | None = None,
                            extra_paths: list[Path] | None = None) -> list[str]:
    """Read the shared note file plus any caller-supplied files, in order."""

    notes = read_notes(note_file(directory, lang), role=role, values=values)
    for path in extra_paths or []:
        notes.extend(read_notes(path, role=role, values=values))
    return notes
