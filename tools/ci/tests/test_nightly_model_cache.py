"""Scheduled Nightly runs restore model caches without uploading them again."""

import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
MODEL_CACHES = (
    ("test-platform.yml", "contracts", "models/"),
    ("performance-test.yml", "component-benchmarks", ".cache/model-runtime"),
)


def runs(step: dict, event: str, cache_hit: str) -> bool:
    """Evaluate the small `if:` grammar the cache steps may use."""
    condition = step.get("if", "True")
    for old, new in (
        ("github.event_name", repr(event)),
        ("steps.models.outputs.cache-hit", repr(cache_hit)),
        ("&&", " and "),
        ("||", " or "),
    ):
        condition = condition.replace(old, new)
    return eval(condition, {"__builtins__": {}})


class NightlyModelCacheTests(unittest.TestCase):
    def cache_steps(self, workflow: str, job: str, path: str) -> list[dict]:
        source = (ROOT / ".github/workflows" / workflow).read_text(encoding="utf-8")
        return [
            step
            for step in yaml.safe_load(source)["jobs"][job]["steps"]
            if step.get("uses", "").startswith("actions/cache")
            and step["with"]["path"] == path
        ]

    def test_scheduled_runs_restore_and_never_save(self) -> None:
        # cache-hit is "true" on an exact hit, "false" on a prefix hit, "" on a miss.
        for workflow, job, path in MODEL_CACHES:
            steps = self.cache_steps(workflow, job, path)
            for event in ("schedule", "pull_request", "workflow_dispatch", "push"):
                for cache_hit in ("true", "false", ""):
                    with self.subTest(workflow=workflow, event=event, hit=cache_hit):
                        restores = saves = False
                        for step in steps:
                            if not runs(step, event, cache_hit):
                                continue
                            action = step["uses"].split("@")[0]
                            restores |= action != "actions/cache/save"
                            saves |= action == "actions/cache/save" or (
                                action == "actions/cache" and cache_hit != "true"
                            )
                        self.assertTrue(restores)
                        self.assertEqual(
                            saves, event != "schedule" and cache_hit != "true"
                        )

    def test_saves_reuse_the_restored_key(self) -> None:
        for workflow, job, path in MODEL_CACHES:
            with self.subTest(workflow=workflow):
                steps = self.cache_steps(workflow, job, path)
                saves = [s for s in steps if s["uses"].startswith("actions/cache/save")]
                for save in saves:
                    self.assertEqual(
                        save["with"]["key"],
                        "${{ steps.models.outputs.cache-primary-key }}",
                    )


if __name__ == "__main__":
    unittest.main()
