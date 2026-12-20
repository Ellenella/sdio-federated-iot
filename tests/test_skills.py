import importlib.util
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("check_skills", ROOT / "scripts" / "check_skills.py")
check_skills = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_skills)


class RepoSkillsTest(unittest.TestCase):
    def test_repository_passes(self):
        self.assertEqual(check_skills.run(ROOT), [])


class CheckerNegativeTest(unittest.TestCase):
    def _repo(self, tmp: Path, skill_text: str, dirname: str = "sdio-handoff") -> Path:
        for doc in check_skills.REQUIRED_DOCS:
            (tmp / doc).parent.mkdir(parents=True, exist_ok=True)
            (tmp / doc).write_text("# doc\n", encoding="utf-8")
        d = tmp / ".claude" / "skills" / dirname
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(skill_text, encoding="utf-8")
        return tmp

    def test_name_mismatch_broken_link_and_abs_path(self):
        with tempfile.TemporaryDirectory() as t:
            root = self._repo(
                Path(t),
                "---\nname: Wrong_Name\ndescription: x\n---\n[a](../../../nope.md)\nC:\\Users\\someone\\x\n",
            )
            errors = "\n".join(check_skills.run(root))
            self.assertIn("not lowercase kebab-case", errors)
            self.assertIn("does not match directory", errors)
            self.assertIn("broken link", errors)
            self.assertIn("absolute user path", errors)
            self.assertIn("missing skills", errors)

    def test_missing_frontmatter(self):
        with tempfile.TemporaryDirectory() as t:
            root = self._repo(Path(t), "# no frontmatter\n")
            self.assertTrue(any("frontmatter" in e for e in check_skills.run(root)))


if __name__ == "__main__":
    unittest.main()
