"""Issue 9986 reproduction: can two saved policy reports answer 'what moved'?

Reports come from the real eval CLIs talking to a stub router. Expected facts are
written by hand from the issue's completion signal.
"""

import json
import re
import subprocess
import sys
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
LOOP = HERE / "router_calibration_loop.py"
CONFORMANCE = HERE / "recipe_conformance.py"

# variant: (decision, signal, status, backend)
BASE = {
    "signal": ("fast", "short", "selected", "m1"),
    "decision": ("fast", "short", "selected", "m1"),
    "backend": ("deep", "long", "selected", "m1"),
    "unavailable": ("deep", "long", "selected", "m1"),
}
CANDIDATE = {
    "signal": ("fast", "greeting", "selected", "m1"),
    "decision": ("deep", "short", "selected", "m1"),
    "backend": ("deep", "long", "selected", "m2"),
    "unavailable": ("deep", "long", "unavailable", ""),
}
# What a reader of the comparison must see: probe -> (before, after).
EXPECTED = {
    "signal": ("short", "greeting"),
    "decision": ("fast", "deep"),
    "backend": ("m1", "m2"),
    "unavailable": ("selected", "unavailable"),
}


@contextmanager
def stub_router(rows, recipe="alpha"):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            decision, signal, status, backend = rows.get(
                body.get("text", "").split(" ")[0], ("fast", "short", "selected", "m1")
            )
            payload = json.dumps(
                {
                    "recipe": recipe,
                    "requested_model": body.get("model", ""),
                    "routing_decision": decision,
                    "selection_status": status,
                    "selected_model": backend,
                    "selection_method": "static" if backend else "",
                    "selection_reason": "" if backend else "no capacity",
                    "recommended_models": ["m1", "m2"],
                    "eval_trace": [{"decision_name": decision, "matched": True}],
                    "decision_result": {
                        "decision_name": decision,
                        "algorithm": "static",
                        "matched_signals": {"keywords": [signal]},
                    },
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


def cli(script, *args):
    return subprocess.run(
        [sys.executable, str(script), *map(str, args)],
        capture_output=True,
        text=True,
        check=False,
    )


def save_report(tmp_path, name, rows):
    """Run the real `eval --scope policy` command and return its saved report."""
    probes = tmp_path / "probes.yaml"
    probes.write_text(
        yaml.safe_dump(
            {
                "schema_version": "v1",
                "name": "alpha",
                "description": "comparison fixture",
                "routing_assets": {"yaml": "config/config.yaml", "dsl": "alpha.dsl"},
                "router_eval_endpoint": "/api/v1/routing/preview",
                "coverage": {
                    f"min_{kind}_assertion_percent": 0.0
                    for kind in ("signal", "projection", "algorithm", "plugin")
                }
                | {
                    "required_request_shapes": [],
                    "min_tag_counts": {},
                    "min_tag_pass_rate": {},
                },
                "decisions": [
                    {
                        "id": decision,
                        "expected_decision": decision,
                        "expected_recipe": "alpha",
                        "variants": [
                            {"id": v, "query": f"{v} request", "tags": ["smoke"]}
                            for v in BASE
                            if BASE[v][0] == decision
                        ],
                    }
                    for decision in ("fast", "deep")
                ],
            }
        )
    )
    path = tmp_path / f"{name}.json"
    with stub_router(rows) as url:
        done = cli(
            LOOP, "eval", "--router-url", url, "--probes", probes,
            "--scope", "policy", "--output", path,
        )  # fmt: skip
    assert path.exists(), done.stderr
    return json.loads(path.read_text())


def answer_by_summary(_tmp_path, before, after):
    """The only public function that accepts two evaluations."""
    from router_calibration_report import render_markdown_summary

    text = render_markdown_summary(
        after["manifest"], before["evaluation"], after["evaluation"], None, None
    )
    return re.sub(r"- Generated at.*\n", "", text)


def answer_by_report(tmp_path, before, after):
    """The only offline command that reads several saved reports."""
    root = tmp_path / "root"
    recipe = {"name": "alpha", "variants": 4, "required_devices": []}
    for side, report in (("a-before", before), ("b-after", after)):
        (root / side).mkdir(parents=True, exist_ok=True)
        (root / side / "eval-report.json").write_text(
            json.dumps({"inventory": recipe, "evaluation": report["evaluation"]})
        )
    (root / "inventory.json").write_text(json.dumps({"recipes": [recipe]}))
    done = cli(CONFORMANCE, "--output-dir", root, "report")
    assert (root / "conformance-report.json").exists(), done.stderr
    return (root / "conformance-report.json").read_text() + (
        root / "conformance-report.md"
    ).read_text()


ANSWERS = pytest.mark.parametrize("answer", [answer_by_summary, answer_by_report])


@ANSWERS
def test_comparison_shows_before_and_after_for_each_moved_probe(tmp_path, answer):
    before = save_report(tmp_path, "before", BASE)
    after = save_report(tmp_path, "after", CANDIDATE)
    # The inputs do hold the facts; only the comparison is in question.
    assert {
        r["variant_id"]: r["selected_model"] for r in after["evaluation"]["results"]
    } == {"signal": "m1", "decision": "m1", "backend": "m2", "unavailable": ""}
    lines = answer(tmp_path, before, after).splitlines()
    unseen = [
        probe
        for probe, (old, new) in EXPECTED.items()
        if not any(
            re.search(rf":{probe}\b.*\b{old}\b.*\b{new}\b", line) for line in lines
        )
    ]
    assert unseen == [], f"no before/after row for {unseen}"


@ANSWERS
def test_comparison_tells_one_backend_change_from_none(tmp_path, answer):
    after = save_report(tmp_path, "after", CANDIDATE)
    moved = save_report(tmp_path, "moved", BASE)
    unmoved = save_report(
        tmp_path, "unmoved", {**BASE, "backend": ("deep", "long", "selected", "m2")}
    )
    assert answer(tmp_path, moved, after) != answer(tmp_path, unmoved, after), (
        "one backend change and zero backend changes give the same output"
    )


@ANSWERS
def test_changed_probe_input_is_visible(tmp_path, answer):
    before = save_report(tmp_path, "before", BASE)
    after = save_report(tmp_path, "after", BASE)
    edited = json.loads(json.dumps(before))
    edited["evaluation"]["results"][0]["query"] = "a different request"
    assert answer(tmp_path, edited, after) != answer(tmp_path, before, after), (
        "a changed input is presented as if the runs were comparable"
    )


@ANSWERS
def test_missing_probe_is_named(tmp_path, answer):
    before = save_report(tmp_path, "before", BASE)
    after = save_report(tmp_path, "after", BASE)
    del before["evaluation"]["results"][0]
    text = answer(tmp_path, before, after)
    assert re.search(r"(?i)(missing|unpaired).*fast:signal|fast:signal.*missing", text)


def test_saved_recipe_report_records_the_decision_model(tmp_path):
    """Same bundle, same answers, another decision model in the deployed config."""
    from recipe_bundle_testing import write_bundle
    from recipe_conformance import REPO_ROOT

    root = REPO_ROOT / ".repro-9986"
    root.mkdir(exist_ok=True)
    import shutil

    try:
        name = write_bundle(root, "business")
        config_path = root / name / "config.yaml"
        original = config_path.read_text()
        deployed = sorted(set(re.findall(r"artifact: (vllm-sr/[\w.\-]+)", original)))
        assert deployed, "the bundle names its decision model"
        reports = {}
        for model in ("original", "vllm-sr/other-decision-model"):
            text = original
            if model != "original":
                for old in deployed:
                    text = text.replace(old, model)
            runtime = tmp_path / "runtime.yaml"
            runtime.write_text(text)
            out = tmp_path / model.replace("/", "-")
            with stub_router({}, "business") as url:
                done = cli(
                    CONFORMANCE, "--recipes-root", root, "--output-dir", out,
                    "eval", "--recipe", name, "--router-url", url,
                    "--runtime-config", runtime, "--scope", "policy",
                )  # fmt: skip
            path = out / name / "eval-report.json"
            assert path.exists(), done.stderr[-2000:]
            report = json.loads(path.read_text())
            for key in ("router_url", "evaluated_at", "performance"):
                report["evaluation"].pop(key)
            for row in report["evaluation"]["results"]:
                row.pop("latency_ms")
            reports[model] = json.dumps(report, sort_keys=True)
    finally:
        shutil.rmtree(root)
    before, after = reports.values()
    print("models in config:", deployed)
    print("models in report:", [m for m in deployed if m in before])
    assert before != after, "reports from two decision models are identical"
