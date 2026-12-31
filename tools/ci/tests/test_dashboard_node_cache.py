"""The Dashboard job caches npm downloads, not the tree that npm ci deletes."""

import unittest
from pathlib import Path, PurePosixPath

import yaml

ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = ROOT / ".github/workflows/dashboard-test.yml"
INSTALLED = PurePosixPath("dashboard/frontend/node_modules")
LOCKFILE = "dashboard/frontend/package-lock.json"


class DashboardNodeCacheTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        cls.caches = [
            (step["with"]["path"].split(), step["with"]["key"])
            for step in workflow["jobs"]["dashboard-test"]["steps"]
            if step.get("uses", "").startswith("actions/cache")
        ]

    def test_no_cache_carries_the_installed_tree(self) -> None:
        for paths, _ in self.caches:
            for path in paths:
                with self.subTest(path=path):
                    cached = PurePosixPath(path)
                    self.assertNotIn("node_modules", cached.parts)
                    self.assertFalse(INSTALLED.is_relative_to(cached))

    def test_npm_downloads_are_cached_per_lockfile(self) -> None:
        keys = [key for paths, key in self.caches if "~/.npm" in paths]
        self.assertEqual(len(keys), 1)
        self.assertIn(f"hashFiles('{LOCKFILE}')", keys[0])


if __name__ == "__main__":
    unittest.main()
