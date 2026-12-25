import argparse
import importlib
import io
import itertools
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

maintainer_board = importlib.import_module("maintainer_board")


class MaintainerBoardIssueCreationTests(unittest.TestCase):
    def test_release_issue_creation_has_no_parallel_track_taxonomy(self) -> None:
        args = argparse.Namespace(
            release_plan="unused.md",
            include_matched=True,
            labels="wg/evaluation-quality",
            prefix="[Release]",
            milestone=None,
        )
        policy = {
            "labels": {"lifecycle": {"needs_acceptance": "needs-acceptance"}},
            "public_artifact_policy": {},
        }
        with mock.patch.object(
            maintainer_board, "open_release_tasks", return_value=["Qualify v1"]
        ):
            actions = maintainer_board.create_issue_actions(args, policy)

        self.assertEqual(
            actions[0]["labels"],
            ["needs-acceptance", "wg/evaluation-quality"],
        )
        self.assertNotIn("Release Track", actions[0]["body"])

    def test_track_argument_is_rejected_instead_of_kept_for_compatibility(self) -> None:
        parser = maintainer_board.build_parser()
        with mock.patch("sys.stderr", new=io.StringIO()), self.assertRaises(SystemExit):
            parser.parse_args(
                [
                    "create-issues",
                    "--release-plan",
                    "release.md",
                    "--track",
                    "ops",
                ]
            )


class FakeGitHub:
    """Answer the board's gh calls from a repository that can change mid-read."""

    request_limit = 1000
    checks_per_page = 100

    def __init__(self, issues: int, pull_requests: int) -> None:
        self.open = {
            "issues": list(range(issues, 0, -1)),
            "pullRequests": list(range(10_000 + pull_requests, 10_000, -1)),
        }
        self.checks: dict[int, list[dict]] = {}
        self.event = None  # Runs once per kind, before its second page.
        self.damage = None  # Alters every page after the first.
        self.labels = 1
        self.empty_details = False  # `gh pr view` succeeds but prints nothing.
        self.changed: set[str] = set()
        self.requests = 0

    def run(self, command: list[str], **_kwargs) -> subprocess.CompletedProcess:
        self.requests += 1
        if self.requests > self.request_limit:
            raise AssertionError("the board keeps asking for pages")
        if self.empty_details and command[1:3] == ["pr", "view"]:
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
        answer = self.answer(command[1:])
        if answer is None:
            return subprocess.CompletedProcess(command, 1, stdout="", stderr="failed")
        return subprocess.CompletedProcess(
            command, 0, stdout=json.dumps(answer), stderr=""
        )

    def answer(self, args: list[str]) -> object:
        if args[:2] == ["api", "graphql"]:
            fields = dict(arg.split("=", 1) for arg in args if "=" in arg)
            return self.page(fields)
        if args[:2] == ["issue", "list"]:
            numbers = self.open["issues"][: int(args[args.index("--limit") + 1])]
            if self.damage:  # This command gives no total to compare with.
                numbers = numbers[:-1]
            return [self.item(number) for number in numbers]
        if args[:2] == ["pr", "view"]:
            return {"statusCheckRollup": self.checks.get(int(args[2]), [])}
        if args[:2] == ["label", "list"] or "milestones" in args[1]:
            return []
        raise AssertionError(f"unexpected gh call: {args}")

    def page(self, fields: dict[str, str]) -> dict | None:
        query = fields["query"]
        if "states: OPEN" not in query or "direction: DESC" not in query:
            raise AssertionError("the query must ask for open items, newest first")
        kind = "pullRequests" if "pullRequests(" in query else "issues"
        later = "cursor" in fields
        if later and self.event and kind not in self.changed:
            self.changed.add(kind)
            self.event(self.open[kind])
        before = int(fields.get("cursor", 1_000_000))
        unread = [number for number in self.open[kind] if number < before]
        numbers = unread[: int(fields["size"])]
        page = {
            "totalCount": len(self.open[kind]),
            "pageInfo": {
                "hasNextPage": len(numbers) < len(unread),
                "endCursor": str(numbers[-1]) if numbers else None,
            },
            "nodes": [self.node(number, query) for number in numbers],
        }
        if later and self.damage:
            page = self.damage(page, self.node(self.open[kind][0], query))
        return page and {"data": {"repository": {kind: page}}}

    def item(self, number: int) -> dict:
        item = {
            "number": number,
            "title": f"item {number}",
            "url": f"https://example.test/{number}",
            "createdAt": "2026-01-01T00:00:00Z",
            "updatedAt": "2026-01-02T00:00:00Z",
            "author": {"login": "reporter"},
            "milestone": {"title": "v1"},
            "labels": [{"name": f"label {index}"} for index in range(self.labels)],
            "assignees": [{"login": "owner"}],
        }
        if number in self.open["pullRequests"]:
            item |= {
                "isDraft": False,
                "reviewDecision": "APPROVED",
                "mergeStateStatus": "CLEAN",
                "headRefName": "fix",
                "baseRefName": "main",
            }
        return item

    def node(self, number: int, query: str) -> dict:
        asked = re.findall(r"\w+", query)
        node = {
            field: value for field, value in self.item(number).items() if field in asked
        }
        for field in ("labels", "assignees"):
            size = int(re.search(rf"{field}\(first: (\d+)\)", query)[1])
            node[field] = {"nodes": node[field][:size]}
        checks = self.checks.get(number)
        if "statusCheckRollup" in query:
            asked = re.findall(r"\w+", query.split("contexts(")[1])
            node["statusCheckRollup"] = checks and {
                "contexts": {
                    "pageInfo": {"hasNextPage": len(checks) > self.checks_per_page},
                    "nodes": [
                        {field: check[field] for field in check if field in asked}
                        for check in checks[: self.checks_per_page]
                    ],
                }
            }
        return node


# Each of these leaves an open item out of the pages that the board reads.
def failed_page(_page: dict, _newest: dict) -> None:
    return None


def short_page(page: dict, _newest: dict) -> dict:
    return {**page, "nodes": page["nodes"][:-1]}


def short_page_while_a_read_item_closes(page: dict, newest: dict) -> dict:
    return {**short_page(page, newest), "totalCount": page["totalCount"] - 1}


def item_repeated_in_place_of_another(page: dict, newest: dict) -> dict:
    return {**page, "nodes": [newest, *page["nodes"][1:]]}


def empty_page(page: dict, _newest: dict) -> dict:
    page_info = {"hasNextPage": True, "endCursor": None}
    return {**page, "nodes": [], "pageInfo": page_info}


def repeated_page(page: dict, newest: dict) -> dict:
    page_info = {"hasNextPage": True, "endCursor": str(newest["number"])}
    return {**page, "nodes": [newest], "pageInfo": page_info}


# These change which items are open while the board reads the pages.
def item_opens(numbers: list[int]) -> None:
    numbers.insert(0, numbers[0] + 1)


def item_closes(numbers: list[int]) -> None:
    numbers.pop()


def newest_item_closes_and_an_old_one_reopens(numbers: list[int]) -> None:
    numbers.pop(0)
    numbers.append(numbers[-1] - 1)


def item_opens_and_another_closes(numbers: list[int]) -> None:
    item_opens(numbers)
    item_closes(numbers)


class MaintainerBoardCoverageTests(unittest.TestCase):
    def sync(self, github: FakeGitHub, *options: str) -> dict:
        with tempfile.TemporaryDirectory() as output:
            self.run_sync(github, output, *options)
            return json.loads((Path(output) / "current.json").read_text())["raw"]

    def run_sync(self, github: FakeGitHub, output: str, *options: str) -> None:
        with (
            mock.patch.object(maintainer_board.subprocess, "run", github.run),
            mock.patch("sys.stdout", new=io.StringIO()),
            mock.patch("sys.stderr", new=io.StringIO()),
            mock.patch.object(
                sys, "argv", ["board", "sync", "--output-dir", output, *options]
            ),
        ):
            self.assertEqual(maintainer_board.main(), 0)

    def reported(self, raw: dict) -> dict[str, list[int]]:
        return {
            "issues": [item["number"] for item in raw["issues"]],
            "pullRequests": [item["number"] for item in raw["pull_requests"]],
        }

    def test_sync_reports_every_open_item_unless_a_limit_is_given(self) -> None:
        cases = [
            ("nothing open", 0, 0, (), 0, 0),
            ("one full page", 100, 25, (), 100, 25),
            ("busy repository", 572, 388, (), 572, 388),
            (
                "explicit limits",
                572,
                388,
                ("--issue-limit", "120", "--pr-limit", "30"),
                120,
                30,
            ),
            (
                "limits above the queue",
                3,
                2,
                ("--issue-limit", "120", "--pr-limit", "30"),
                3,
                2,
            ),
        ]
        for name, issues, prs, options, want_issues, want_prs in cases:
            github = FakeGitHub(issues, prs)
            with self.subTest(name):
                reported = self.reported(self.sync(github, *options))
                self.assertEqual(
                    {kind: len(numbers) for kind, numbers in reported.items()},
                    {"issues": want_issues, "pullRequests": want_prs},
                )
                self.assertEqual(
                    reported["issues"], github.open["issues"][:want_issues]
                )
                self.assertEqual(
                    reported["pullRequests"], github.open["pullRequests"][:want_prs]
                )

    def test_sync_reports_the_details_of_every_item(self) -> None:
        github = FakeGitHub(1, 1)
        github.labels = 50
        raw = self.sync(github)
        for item in raw["issues"] + raw["pull_requests"]:
            want = github.item(item["number"])
            with self.subTest(item["title"]):
                self.assertEqual({field: item.get(field) for field in want}, want)

    def test_sync_reports_all_100_labels_of_an_issue(self) -> None:
        github = FakeGitHub(1, 0)
        github.labels = 100
        self.assertEqual(len(self.sync(github)["issues"][0]["labels"]), 100)

    def test_sync_rejects_a_limit_below_one(self) -> None:
        options = ("--issue-limit", "--pr-limit")
        for option, limit in itertools.product(options, ("0", "-1")):
            with (
                self.subTest(option=option, limit=limit),
                tempfile.TemporaryDirectory() as output,
            ):
                with self.assertRaises(SystemExit) as stopped:
                    self.run_sync(FakeGitHub(3, 3), output, option, limit)
                self.assertNotIn(stopped.exception.code, (0, None))

    def test_sync_writes_no_report_when_open_items_are_missing(self) -> None:
        faults = (
            failed_page,
            short_page,
            short_page_while_a_read_item_closes,
            item_repeated_in_place_of_another,
            empty_page,
            repeated_page,
        )
        sizes = {"issues": (130, 0), "pull requests": (0, 40)}
        for fault, kind in itertools.product(faults, sizes):
            github = FakeGitHub(*sizes[kind])
            github.damage = fault
            with (
                self.subTest(fault=fault.__name__, kind=kind),
                tempfile.TemporaryDirectory() as output,
            ):
                with self.assertRaises(SystemExit) as stopped:
                    self.run_sync(github, output)
                self.assertNotIn(stopped.exception.code, (0, None))
                files = [path for path in Path(output).rglob("*") if path.is_file()]
                self.assertEqual(files, [])

    def test_sync_succeeds_when_items_open_or_close_between_pages(self) -> None:
        cases = (
            (item_opens, 130, 40),
            (item_closes, 129, 39),
            (item_opens_and_another_closes, 130, 40),
            (newest_item_closes_and_an_old_one_reopens, 130, 40),
        )
        for event, want_issues, want_prs in cases:
            github = FakeGitHub(130, 40)
            github.event = event
            with self.subTest(event.__name__):
                reported = self.reported(self.sync(github))
                self.assertEqual(github.changed, {"issues", "pullRequests"})
                self.assertEqual(
                    {kind: len(set(numbers)) for kind, numbers in reported.items()},
                    {"issues": want_issues, "pullRequests": want_prs},
                )

    def test_sync_reads_the_list_again_after_a_short_page(self) -> None:
        limits = ("--issue-limit", "120", "--pr-limit", "30")
        for kind, size in (("issues", (130, 0)), ("pullRequests", (0, 40))):
            for options, short_reads in (((), 2), (limits, 1)):
                github = FakeGitHub(*size)
                faults = iter([short_page] * short_reads)
                github.damage = lambda page, newest, faults=faults: next(
                    faults, lambda page, _newest: page
                )(page, newest)
                with self.subTest(kind=kind, options=options):
                    reported = self.reported(self.sync(github, *options))[kind]
                    want = github.open[kind][: len(reported)]
                    self.assertEqual(reported, want)
                    self.assertIsNone(next(faults, None))

    def test_sync_reads_the_checks_of_every_pull_request(self) -> None:
        passed = {"name": "unit", "status": "COMPLETED", "conclusion": "SUCCESS"}
        running = {"name": "unit", "status": "IN_PROGRESS", "conclusion": None}
        failed = {"context": "deploy", "state": "FAILURE"}
        cases = [
            ("unknown", None),
            ("green", [passed]),
            ("pending", [passed, running]),
            ("failing", [passed, failed]),
            ("failing", [passed] * 100 + [failed]),
        ]
        github = FakeGitHub(0, len(cases))
        numbers = github.open["pullRequests"]
        github.checks = dict(zip(numbers, [checks for _, checks in cases], strict=True))
        states = {
            pr["number"]: maintainer_board.check_state(pr)
            for pr in self.sync(github)["pull_requests"]
        }
        want = dict(zip(numbers, [state for state, _ in cases], strict=True))
        self.assertEqual(states, want)

    def test_sync_reports_unknown_checks_when_github_returns_no_details(self) -> None:
        github = FakeGitHub(0, 1)
        passed = {"name": "unit", "status": "COMPLETED", "conclusion": "SUCCESS"}
        github.checks = {github.open["pullRequests"][0]: [passed] * 101}
        github.empty_details = True
        (pr,) = self.sync(github)["pull_requests"]
        self.assertEqual(maintainer_board.check_state(pr), "unknown")


if __name__ == "__main__":
    unittest.main()
