"""报告说明句的读取合同：文件驱动、按角色过滤、可填占位符。"""

from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from runner.report_notes import note_file, read_notes, read_notes_for_language  # noqa: E402


class NoteFileTest(unittest.TestCase):
    def _write(self, text: str) -> pathlib.Path:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = pathlib.Path(directory.name) / "bench-notes.en.txt"
        path.write_text(text, encoding="utf-8")
        return path

    def test_comments_and_blank_lines_are_ignored(self):
        path = self._write("# comment\n\nboard: one\n")
        self.assertEqual(read_notes(path), ["one"])

    def test_an_indented_line_extends_the_note_above(self):
        path = self._write("board: first part\n  second part\n")
        self.assertEqual(read_notes(path), ["first part second part"])

    def test_a_role_tag_filters_notes(self):
        path = self._write("board: only board\nqemu: only qemu\nuntagged\n")
        self.assertEqual(read_notes(path, role="board"), ["only board", "untagged"])
        self.assertEqual(read_notes(path, role="qemu"), ["only qemu", "untagged"])
        self.assertEqual(len(read_notes(path)), 3)

    def test_placeholders_are_filled(self):
        path = self._write("board: {pairs} measurements per side\n")
        self.assertEqual(read_notes(path, values={"pairs": 10}),
                         ["10 measurements per side"])

    def test_an_unknown_placeholder_is_an_error(self):
        path = self._write("board: {missing}\n")
        with self.assertRaisesRegex(ValueError, "cannot fill"):
            read_notes(path, values={})

    def test_a_missing_file_yields_no_notes(self):
        self.assertEqual(read_notes(pathlib.Path("/nonexistent/notes.txt")), [])

    def test_language_selects_the_file_name(self):
        self.assertEqual(note_file("/x", "zh").name, "bench-notes.zh.txt")

    def test_extra_files_are_appended_in_order(self):
        first = self._write("board: shared\n")
        second = first.with_name("app.txt")
        second.write_text("board: app specific\n", encoding="utf-8")
        notes = read_notes_for_language(first.parent, lang="en", role="board",
                                        extra_paths=[second])
        self.assertEqual(notes, ["shared", "app specific"])


if __name__ == "__main__":
    unittest.main()
