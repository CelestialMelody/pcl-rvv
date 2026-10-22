"""开源发布候选边界的行为合同测试。"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
CHECKER = ROOT / "scripts" / "check_release.py"


class ReleaseHygieneCliTests(unittest.TestCase):
    def _run(self, repo: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable,
                str(CHECKER),
                "--repo-root",
                str(repo),
                "--project-root",
                "test-rvv/e2e",
            ],
            check=False,
            capture_output=True,
            text=True,
        )

    def _make_clean_project(self, repo: Path) -> Path:
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        project = repo / "test-rvv" / "e2e"
        (project / "doc").mkdir(parents=True)
        (project / "scripts").mkdir()
        (project / "tests").mkdir()
        (repo / "test-rvv" / ".gitignore").write_text(
            "**/build/\n**/log/**\n**/tmp/\n**/__pycache__/\n"
            "**/.local/\n**/data/generated/\n**/config.mk\n",
            encoding="utf-8",
        )
        required = [
            "README.md",
            "README.zh.md",
            "doc/harness-architecture.zh.md",
            "doc/harness-contract-reference.zh.md",
            "doc/configuration.zh.md",
            "doc/data-sources.zh.md",
            "doc/test-programs.zh.md",
            "doc/testing.zh.md",
            "doc/benchmark.zh.md",
            "doc/results.zh.md",
        ]
        for relative in required:
            path = project / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"# {path.stem}\n", encoding="utf-8")
        (project / "Makefile").write_text("help:\n\t@echo help\n", encoding="utf-8")
        (project / "README.md").write_text(
            "# Demo\n\n[Architecture](doc/harness-architecture.zh.md)\n",
            encoding="utf-8",
        )
        return project

    def test_clean_candidate_tree_passes(self) -> None:
        """缺少候选枚举或链接验证会让合法发布树失败。"""
        self.assertTrue(CHECKER.is_file(), "the release checker is not implemented yet")
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary)
            self._make_clean_project(repo)
            result = self._run(repo)

        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["status"], "passed")
        self.assertEqual(payload["errors"], [])
        self.assertGreaterEqual(payload["candidate_count"], 10)

    def test_rejects_forbidden_content_paths_and_broken_links(self) -> None:
        """漏掉任一发布污染类型都会让非法候选被放行。"""
        self.assertTrue(CHECKER.is_file(), "the release checker is not implemented yet")
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary)
            project = self._make_clean_project(repo)
            forbidden = project / "data" / "generated" / "leak.txt"
            forbidden.parent.mkdir(parents=True)
            forbidden.write_text("generated\n", encoding="utf-8")
            subprocess.run(
                ["git", "-C", str(repo), "add", "-f", str(forbidden.relative_to(repo))],
                check=True,
            )
            process_marker = "ta" + "sk7"
            private_path = "/" + "home/example/private"
            private_address = "192" + ".168.55.2"
            (project / "README.zh.md").write_text(
                "# Demo\n\n[missing](doc/missing.zh.md)\n\n"
                f"{process_marker}\n{private_path}\n{private_address}\n",
                encoding="utf-8",
            )
            result = self._run(repo)

        self.assertEqual(result.returncode, 1)
        payload = json.loads(result.stdout)
        categories = {item["category"] for item in payload["errors"]}
        self.assertEqual(
            categories,
            {"broken_markdown_link", "forbidden_content", "forbidden_path"},
        )

    def test_rejects_lowercase_process_marker(self) -> None:
        """小写内部编号不能绕过过程性内容检查。"""
        self.assertTrue(CHECKER.is_file(), "the release checker is not implemented yet")
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary)
            project = self._make_clean_project(repo)
            (project / "README.zh.md").write_text(
                "# Demo\n\n" + "ta" + "sk7 internal note\n",
                encoding="utf-8",
            )
            result = self._run(repo)

        self.assertEqual(result.returncode, 1)
        payload = json.loads(result.stdout)
        self.assertEqual(
            {item["category"] for item in payload["errors"]},
            {"forbidden_content"},
        )

    def test_rejects_private_paths_after_cjk_and_ascii_punctuation(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary)
            project = self._make_clean_project(repo)
            home_path = "/" + "home/example/private"
            users_path = "/" + "Users/example/private"
            (project / "README.zh.md").write_text(
                f"# Demo\n\n工作目录：{home_path}\nworkspace={users_path}\n",
                encoding="utf-8",
            )
            result = self._run(repo)

        self.assertEqual(result.returncode, 1)
        payload = json.loads(result.stdout)
        self.assertEqual(
            {item["category"] for item in payload["errors"]},
            {"forbidden_content"},
        )

    def test_rejects_links_into_ignored_paths_even_when_present(self) -> None:
        """链接指向被忽略目录时必须判错，不能因为本机文件还在就放行。

        否则同一份文档会在日志存在时通过、清理后失败，而发布树里那个目标
        从来都不存在。
        """
        self.assertTrue(CHECKER.is_file(), "the release checker is not implemented yet")
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary)
            project = self._make_clean_project(repo)
            target = project / "log" / "board" / "report.txt"
            target.parent.mkdir(parents=True)
            target.write_text("benchmark\n", encoding="utf-8")
            (project / "README.zh.md").write_text(
                "# Demo\n\n[report](log/board/report.txt)\n",
                encoding="utf-8",
            )
            self.assertTrue(target.is_file(), "the ignored target must exist for this case")
            result = self._run(repo)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(
            {item["category"] for item in payload["errors"]},
            {"broken_markdown_link"},
        )

    def test_current_project_is_release_clean(self) -> None:
        """公开树重新出现归档依赖或内部过程标记时必须阻断发布。"""
        self.assertTrue(CHECKER.is_file(), "the release checker is not implemented yet")
        result = subprocess.run(
            [sys.executable, str(CHECKER)],
            cwd=ROOT,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
