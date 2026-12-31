"""Behaviour of `recipe_conformance.py compare BASE CANDIDATE` on saved reports."""

import copy
import hashlib
import io
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stderr
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from router_calibration_probe import Probe

CLI = Path(__file__).resolve().parent / "recipe_conformance.py"
ZERO = {
    "compared": 0,
    "decision_changed": 0,
    "signals_changed": 0,
    "selection_status_changed": 0,
    "backend_changed": 0,
    "backend_unchanged": 0,
    "backend_unidentified": 0,
}


def row(probe_id, decision="plan", model="strong", status="selected", signals=()):
    return {
        "id": probe_id,
        "actual_decision": decision,
        "selected_model": model,
        "selection_status": status,
        "matched_signals": {"keywords": list(signals)} if signals else {},
        "recipe_matched": True,
        "signal_errors_matched": True,
        "model_matched": True,
        "selection_structure_matched": True,
        "query": "SECRET PROMPT",
        "messages": [{"role": "user", "content": "SECRET PROMPT"}],
    }


def digest(text):
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


def report(rows, recipe="software", decision_model="d3-mini", inputs=None):
    """`inputs` are the declared probe ids; by default the ids of the rows."""
    return {
        "inventory": {"identity": {"id": recipe, "version": "1.0.0"}},
        "provenance": {
            "decision_model": {"repo": decision_model, "revision": "r1"},
            "backend_bindings": digest("bindings"),
            "probe_inputs": {i: digest(i) for i in inputs or [r["id"] for r in rows]},
        },
        "evaluation": {"results": rows},
    }


def changed(value, *path_and_new):
    *path, new = path_and_new
    result = copy.deepcopy(value)
    target = result
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = new
    return result


BASE_ROWS = [
    row("signal", signals=["a"]),
    row("decision"),
    row("backend"),
    row("unavailable"),
]
CANDIDATE_ROWS = [
    row("signal", signals=["b"]),
    row("decision", decision="titles"),
    row("backend", model="fast"),
    # A refused selection that still names a model did not identify a backend.
    row("unavailable", status="unavailable"),
]
IDS = [r["id"] for r in BASE_ROWS]
SAME = ZERO | {"compared": 4, "backend_unchanged": 4}
ONE_LESS = ZERO | {"compared": 3, "backend_unchanged": 3}
CHANGED_TOTALS = {
    "compared": 4,
    "decision_changed": 1,
    "signals_changed": 1,
    "selection_status_changed": 1,
    "backend_changed": 1,
    "backend_unchanged": 2,
    "backend_unidentified": 1,
}


class CompareCommandTest(unittest.TestCase):
    def run_compare(self, base, candidate):
        """Each side is a list of reports, or a map of relative path to report."""
        with tempfile.TemporaryDirectory() as temporary:
            roots = []
            for side, reports in (("base", base), ("candidate", candidate)):
                root = Path(temporary) / side
                root.mkdir()
                if isinstance(reports, list):
                    files = {
                        f"{index}/eval-report.json": content
                        for index, content in enumerate(reports)
                    }
                else:
                    files = reports
                for name, content in files.items():
                    path = root / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    text = content if isinstance(content, str) else json.dumps(content)
                    path.write_text(text, encoding="utf-8")
                roots.append(str(root))
            return subprocess.run(
                [sys.executable, str(CLI), "compare", *roots],
                capture_output=True,
                text=True,
                check=False,
            )

    def check(self, base, candidate, code, totals, excluded=(), changes=None):
        process = self.run_compare(base, candidate)
        self.assertEqual(process.returncode, code, process.stderr)
        output = json.loads(process.stdout)
        self.assertEqual(output["totals"], ZERO | totals)
        self.assertEqual(
            sorted((r["recipe"], r["id"], r["reason"]) for r in output["excluded"]),
            sorted(excluded),
        )
        if changes is not None:
            self.assertEqual(
                sorted((c["recipe"], c["id"]) for c in output["changes"]),
                sorted(changes),
            )
        self.assertNotIn("SECRET", process.stdout)
        return output

    def test_comparison(self):
        base = report(BASE_ROWS)
        candidate = report(CANDIDATE_ROWS, decision_model="vela")
        small = report(BASE_ROWS[:2], recipe="business")
        small_after = report(
            [BASE_ROWS[0], CANDIDATE_ROWS[1]],
            recipe="business",
            decision_model="vela",
        )
        route_changes = [("software", i) for i in IDS]
        two_recipes = CHANGED_TOTALS | {
            "compared": 6,
            "decision_changed": 2,
            "backend_unchanged": 4,
        }
        cases = [
            ("identical results", [base], [base], SAME, []),
            ("changed routes", [base], [candidate], CHANGED_TOTALS, route_changes),
            (
                "reordered rows and reports, ids reused across recipes",
                [base, small],
                [
                    small_after,
                    report(CANDIDATE_ROWS[::-1], decision_model="vela"),
                ],
                two_recipes,
                [*route_changes, ("business", "decision")],
            ),
            (
                "report-all layout",
                {"recipes/software/eval-report.json": base},
                {"recipes/software/eval-report.json": candidate},
                CHANGED_TOTALS,
                route_changes,
            ),
        ]
        for name, left, right, totals, changes in cases:
            with self.subTest(name):
                self.check(left, right, 0, totals, changes=changes)

    def test_changes_name_each_difference(self):
        after = changed(
            report(CANDIDATE_ROWS, decision_model="vela"),
            "provenance",
            "decision_model",
            "note",
            "SECRET PROMPT",
        )
        output = self.check(
            [report(BASE_ROWS)], [after], 0, CHANGED_TOTALS, changes=None
        )
        changes = {c["id"]: c for c in output["changes"]}
        self.assertEqual(
            changes["signal"]["signals"],
            {"added": ["keywords:b"], "removed": ["keywords:a"]},
        )
        self.assertEqual(changes["decision"]["decision"], ["plan", "titles"])
        self.assertEqual(changes["decision"]["backend"], ["strong", "strong"])
        self.assertEqual(changes["backend"]["backend"], ["strong", "fast"])
        self.assertEqual(
            changes["unavailable"]["selection_status"], ["selected", "unavailable"]
        )
        self.assertIsNone(changes["unavailable"]["backend"])
        self.assertEqual(
            {kind: [k["id"] for k in v] for kind, v in output["backends"].items()},
            {"unchanged": ["decision", "signal"], "unidentified": ["unavailable"]},
        )
        self.assertEqual(
            output["decision_models"],
            {
                "software": [
                    {"repo": "d3-mini", "revision": "r1"},
                    {"repo": "vela", "revision": "r1"},
                ]
            },
        )

    def test_rows_that_cannot_be_compared_are_named(self):
        base = report(BASE_ROWS)
        without = report(BASE_ROWS[1:], inputs=IDS)
        swapped = changed(base, "provenance", "probe_inputs", "signal", digest("x"))
        empty = changed(base, "provenance", "probe_inputs", "signal", "")
        undeclared = report(BASE_ROWS, inputs=IDS[1:])
        duplicated = report([*BASE_ROWS, row("signal")])

        def first(key, value):
            return changed(base, "evaluation", "results", 0, key, value)

        unfinished = copy.deepcopy(base)
        del unfinished["evaluation"]["results"][0]["matched_signals"]
        cases = [
            ("no signals recorded", base, unfinished, "incomplete_row"),
            ("no decision", base, first("actual_decision", None), "incomplete_row"),
            (
                "no recipe verdict",
                base,
                first("recipe_matched", None),
                "incomplete_row",
            ),
            (
                "another entrypoint",
                base,
                first("model_matched", False),
                "entrypoint_mismatch",
            ),
            ("missing in candidate", base, without, "missing_in_candidate"),
            ("missing in base", without, base, "missing_in_base"),
            ("missing in both", without, without, "missing_in_both"),
            ("changed probe input", base, swapped, "changed_input"),
            ("empty digests", empty, empty, "changed_input"),
            ("no digest", undeclared, undeclared, "changed_input"),
            ("duplicate id", base, duplicated, "ambiguous"),
            ("request error", base, first("error", "timed out"), "request_error"),
            (
                "unexpected signal error",
                base,
                first("signal_errors_matched", False),
                "signal_error",
            ),
            (
                "recipe not matched",
                base,
                first("recipe_matched", False),
                "recipe_mismatch",
            ),
            (
                "another recipe answered",
                base,
                first("actual_recipe", "other"),
                "recipe_mismatch",
            ),
        ]
        for name, left, right, reason in cases:
            with self.subTest(name):
                self.check(
                    [left], [right], 1, ONE_LESS, [("software", "signal", reason)]
                )

    def test_exit_code_and_totals_for_uneven_sets(self):
        base = report(BASE_ROWS)
        extra = report([*BASE_ROWS, row("extra")])
        business = report(BASE_ROWS, recipe="business")
        lost = report([], inputs=IDS)
        rejected = changed(
            base, "evaluation", "results", 2, "selection_structure_matched", False
        )
        cases = [
            (
                "extra row",
                [base],
                [extra],
                1,
                SAME,
                [("software", "extra", "missing_in_base")],
            ),
            (
                "recipe on one side only",
                [base],
                [base, changed(business, "provenance", "not an object")],
                1,
                SAME,
                [("business", i, "missing_in_base") for i in IDS],
            ),
            (
                "nothing compared",
                [lost],
                [lost],
                1,
                ZERO,
                [("software", i, "missing_in_both") for i in IDS],
            ),
            (
                "rejected selection structure",
                [base],
                [rejected],
                0,
                SAME | {"backend_unchanged": 3, "backend_unidentified": 1},
                [],
            ),
        ]
        for name, left, right, code, totals, excluded in cases:
            with self.subTest(name):
                self.check(left, right, code, totals, excluded)

    def test_incompatible_provenance_is_never_compared(self):
        base = report(BASE_ROWS)
        identity = ("inventory", "identity")
        provenance = ("provenance",)
        model = ("provenance", "decision_model")
        cases = [
            ("version differs", (*identity, "version", "2"), "recipe_version_differs"),
            (
                "bindings differ",
                (*provenance, "backend_bindings", digest("other")),
                "backend_bindings_differ",
            ),
            (
                "empty bindings",
                (*provenance, "backend_bindings", ""),
                "missing_provenance",
            ),
            ("empty version", (*identity, "version", ""), "missing_provenance"),
            ("no repo", (*model, "repo", None), "missing_provenance"),
            ("no revision", (*model, "revision", None), "missing_provenance"),
            ("old report", ("provenance", None), "missing_provenance"),
        ]
        for name, edit, reason in cases:
            other = changed(base, *edit)
            for side, pair in (("candidate", (base, other)), ("base", (other, base))):
                with self.subTest(name, side=side):
                    output = self.check([pair[0]], [pair[1]], 1, ZERO)
                    self.assertEqual(
                        output["incompatible"],
                        [{"recipe": "software", "reasons": [reason]}],
                    )

    def test_merged_shards_compare(self):
        base = report(BASE_ROWS)
        sharded = {
            "software/eval-report.json": base,
            "software/shards/0/eval-report.json": report(BASE_ROWS[:2]),
            "software/shards/1/eval-report.json": report(BASE_ROWS[:1:-1]),
        }
        process = self.run_compare([base], sharded)
        self.assertEqual(process.returncode, 0, process.stderr)

    def test_malformed_input_fails_with_a_message(self):
        base = report(BASE_ROWS)
        nested = {"text": "SECRET PROMPT"}

        def first(key, value):
            return [changed(base, "evaluation", "results", 0, key, value)]

        cases = [
            ("not json", ["{"]),
            ("not a report", [[1]]),
            ("nested too deeply", ["[" * 200_000]),
            ("row without id", [changed(base, "evaluation", "results", [{}])]),
            ("nested decision", first("actual_decision", nested)),
            ("nested model", first("selected_model", nested)),
            ("nested signals", first("matched_signals", {"keywords": [nested]})),
            ("no reports", []),
            (
                "unmerged shards",
                {
                    "recipes/software/eval-report.json": base,
                    "recipes/business/shards/0/eval-report.json": base,
                },
            ),
            ("same recipe twice", [base, base]),
            (
                "shards rerun after the merge",
                {
                    "software/eval-report.json": base,
                    "software/shards/0/eval-report.json": report(CANDIDATE_ROWS),
                },
            ),
        ]
        for name, candidate in cases:
            with self.subTest(name):
                process = self.run_compare([base], candidate)
                self.assertEqual(process.returncode, 1, process.stderr)
                self.assertIn("recipe conformance failed:", process.stderr)
                self.assertNotIn("SECRET", process.stdout + process.stderr)


def config(
    endpoint="a:1",
    ref="strong",
    artifact="d3",
    device="cpu",
    api_key="k1",
    served="m1",
    external="x:1",
    tenant="t1",
    price=1,
    pinned="p1",
    binding="primary",
    fallbacks=(),
    signal_on="pinned",
    native="hosted",
    pinned_fallbacks=(),
    spare="s1",
):
    backend = {
        "name": "local",
        "endpoint": endpoint,
        "api_key": api_key,
        "headers": {"X-Tenant": tenant},
    }
    hosted = {"model": served, "endpoint": external, "auth": {"api_key": api_key}}
    decision = {"artifact": artifact, "device": device, "fallbacks": list(fallbacks)}
    return {
        "providers": {
            "models": [
                {"name": "strong", "backend_refs": [backend], "pricing": price},
                {"name": "native", "deployment": native},
            ]
        },
        "routing": {"signals": {"system_one": [{"deployment": signal_on}]}},
        "recipes": [
            {"name": "r", "decisions": [{"name": "d", "modelRefs": [{"model": ref}]}]}
        ],
        "global": {
            "model_catalog": {
                "system": {"decision_model": {"deployment": binding}},
                "deployments": {
                    "primary": decision,
                    "other": {"artifact": "vela"},
                    "hosted": hosted,
                    "pinned": {"artifact": pinned, "fallbacks": list(pinned_fallbacks)},
                    "spare": {"artifact": spare},
                },
            }
        },
    }


CARD = {"name": "primary", "ready": True, "repo": "org/d3", "revision": "abc"}
KNOWN = {"repo": "org/d3", "revision": "abc"}
UNKNOWN = {"repo": None, "revision": None}


def listing(*cards):
    return {"deployments": list(cards)}


class ProvenanceTest(unittest.TestCase):
    def test_bindings_follow_backends_and_not_the_decision_model(self):
        from recipe_report_compare import backend_bindings  # noqa: PLC0415

        cases = [
            ("decision model artifact", {"artifact": "vela"}, True),
            ("decision model device", {"device": "cuda"}, True),
            ("decision model binding", {"binding": "other"}, True),
            ("rotated credential", {"api_key": "k2"}, True),
            ("backend endpoint", {"endpoint": "b:1"}, False),
            ("backend header", {"tenant": "t2"}, False),
            ("backend pricing", {"price": 2}, False),
            ("deployment a signal pins", {"pinned": "p2"}, False),
            ("referenced deployment model", {"served": "m2"}, False),
            ("referenced deployment endpoint", {"external": "y:1"}, False),
            ("decision model refs", {"ref": "fast"}, False),
        ]
        for name, edit, same in cases:
            with self.subTest(name):
                self.assertEqual(
                    backend_bindings(config()) == backend_bindings(config(**edit)),
                    same,
                )

    def test_bindings_follow_what_a_rule_or_model_names(self):
        from recipe_report_compare import backend_bindings  # noqa: PLC0415

        cases = [
            (
                "a signal names the decision deployment",
                {"signal_on": "primary"},
                {"artifact": "vela"},
                True,
            ),
            (
                "a provider model names the decision deployment",
                {"native": "primary"},
                {"artifact": "vela"},
                False,
            ),
            (
                "a pinned deployment's fallback",
                {"pinned_fallbacks": ["spare"]},
                {"spare": "s2"},
                False,
            ),
        ]
        for name, base, edit, same in cases:
            with self.subTest(name):
                self.assertEqual(
                    backend_bindings(config(**base))
                    == backend_bindings(config(**base, **edit)),
                    same,
                )

    def router(self):
        """A stub router; `answer` maps a path to (status, body)."""
        answer = {}

        class Router(BaseHTTPRequestHandler):
            def do_GET(self):
                status, body = answer.get(self.path, (404, {}))
                self.send_response(status)
                self.end_headers()
                self.wfile.write(json.dumps(body).encode())

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Router)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return answer, f"http://127.0.0.1:{server.server_port}"

    def test_decision_model_is_the_served_card_or_unknown(self):
        from recipe_report_compare import served_decision_model  # noqa: PLC0415

        cases = [
            ("served card", 200, listing(CARD), KNOWN),
            ("not ready", 200, listing(CARD | {"ready": False}), UNKNOWN),
            (
                "no revision",
                200,
                listing(CARD | {"revision": ""}),
                KNOWN | {"revision": None},
            ),
            ("no repo", 200, listing(CARD | {"repo": ""}), KNOWN | {"repo": None}),
            ("other deployment", 200, listing(CARD | {"name": "x"}), UNKNOWN),
            ("listed twice", 200, listing(CARD, CARD), UNKNOWN),
            ("null entry", 200, listing(None, CARD), KNOWN),
            ("deployments is a number", 200, {"deployments": 5}, UNKNOWN),
            ("not an object", 200, ["x"], UNKNOWN),
            ("forbidden", 403, listing(CARD), UNKNOWN),
        ]
        answer, url = self.router()
        for name, status, body, expected in cases:
            with self.subTest(name), redirect_stderr(io.StringIO()):
                answer["/api/v1/inventory/model-runtime"] = (status, body)
                self.assertEqual(served_decision_model(config(), url), expected)
        with self.subTest("has fallbacks"), redirect_stderr(io.StringIO()):
            answer["/api/v1/inventory/model-runtime"] = (200, listing(CARD))
            self.assertEqual(
                served_decision_model(config(fallbacks=["other"]), url), UNKNOWN
            )

    def test_provenance_is_the_routers_active_config_or_unknown(self):
        from recipe_report_compare import (  # noqa: PLC0415
            backend_bindings,
            build_provenance,
            read_router,
        )

        answer, url = self.router()

        def serve(active="h1", status="active", **edit):
            answer.update(
                {
                    "/api/v1/config/hash": (
                        200,
                        {"active_runtime_hash": active, "activation_status": status},
                    ),
                    "/api/v1/config": (200, config(**edit)),
                    "/api/v1/inventory/model-runtime": (200, listing(CARD)),
                }
            )

        def answered(config_hash):
            return {"raw_response": {"config_hash": config_hash}}

        known = (KNOWN, backend_bindings(config(endpoint="live:1")))
        unknown = (UNKNOWN, None)
        probes = [Probe("d", "v", "d:v", "d")]
        cases = [
            ("same config throughout", {}, [answered("h1")], known),
            ("a failed request names none", {}, [{"error": "timeout"}], known),
            ("a row from another config", {}, [answered("h2")], unknown),
            ("a row naming no config", {}, [{}], unknown),
            ("deployed during the run", {"active": "h2"}, [answered("h1")], unknown),
            ("activation pending", {"status": "pending"}, [], unknown),
        ]
        for name, after, rows, expected in cases:
            with self.subTest(name), redirect_stderr(io.StringIO()):
                serve(endpoint="live:1")
                before = read_router(url)
                serve(endpoint="live:1", **after)
                result = build_provenance(probes, rows, url, before)
                self.assertEqual(
                    (result["decision_model"], result["backend_bindings"]), expected
                )
                self.assertEqual(list(result["probe_inputs"]), ["d:v"])

        with self.subTest("an unread config did not change"):
            with redirect_stderr(io.StringIO()) as stderr:
                serve(status="pending")
                build_provenance(probes, [answered("h1")], url, read_router(url))
            self.assertNotIn("changed during", stderr.getvalue())

    def test_shards_keep_provenance_only_when_they_agree(self):
        from recipe_report_compare import merge_provenance  # noqa: PLC0415

        first, second = report([row("a")]), report([row("b")])
        merged = merge_provenance([first, second])
        self.assertEqual(sorted(merged["probe_inputs"]), ["a", "b"])
        cases = [
            ("other decision model", report([row("b")], decision_model="vela")),
            (
                "other recipe version",
                changed(second, "inventory", "identity", "version", "2"),
            ),
            (
                "conflicting probe digest",
                changed(first, "provenance", "probe_inputs", "a", digest("x")),
            ),
            ("old shard", {"evaluation": {}}),
        ]
        for name, shard in cases:
            for order, pair in (("after", (first, shard)), ("before", (shard, first))):
                with self.subTest(name, order=order):
                    self.assertIsNone(merge_provenance(list(pair)))


if __name__ == "__main__":
    unittest.main()
