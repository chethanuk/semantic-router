"""Offline comparison of two saved recipe evaluation report sets."""

from __future__ import annotations

import hashlib
import json
import re
import sys
from collections import Counter
from http import HTTPStatus
from http.client import HTTPException
from pathlib import Path
from typing import Any

from router_calibration_evaluation import _build_request_payload
from router_calibration_http import http_json, normalize_router_url
from router_calibration_probe import Probe

CONFIG_PATH = "/api/v1/config"
CONFIG_HASH_PATH = "/api/v1/config/hash"
INVENTORY_PATH = "/api/v1/inventory/model-runtime"
# Provider model keys that never change which backend answers.
IGNORED_MODEL_KEYS = ("reliability", "description")
# Selection statuses that name a backend; the others defer or refuse one.
CONCRETE_STATUSES = ("selected", "planned_final", "fallback")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
ROW_TEXT = ("actual_decision", "selected_model", "selection_status")
ROW_FLAGS = ("recipe_matched", "signal_errors_matched", "model_matched")
TOTALS = (
    "compared",
    "decision_changed",
    "signals_changed",
    "selection_status_changed",
    "backend_changed",
    "backend_unchanged",
    "backend_unidentified",
)


def _digest(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
    return "sha256:" + hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _model_refs(node: Any, path: tuple[str, ...] = ()) -> list[Any]:
    """Every decision's modelRefs, wherever the config nests its decisions."""
    if isinstance(node, list):
        return [ref for item in node for ref in _model_refs(item, path)]
    if not isinstance(node, dict):
        return []
    if "name" in node:
        path = (*path, str(node["name"]))
    found = [[path, node["modelRefs"]]] if "modelRefs" in node else []
    return found + [ref for item in node.values() for ref in _model_refs(item, path)]


def _without_secrets(value: Any) -> Any:
    if isinstance(value, list):
        return [_without_secrets(item) for item in value]
    if not isinstance(value, dict):
        return value
    return {
        key: _without_secrets(item)
        for key, item in value.items()
        # The one plaintext credential; rotating it changes no backend.
        if key != "api_key"
    }


def _catalog(config: dict[str, Any]) -> dict[str, Any]:
    return (config.get("global") or {}).get("model_catalog") or {}


def _named_deployments(node: Any) -> set[str]:
    """Every deployment a rule, selector or backend names for itself."""
    if isinstance(node, list):
        return set().union(*map(_named_deployments, node))
    if not isinstance(node, dict):
        return set()
    named = node.get("deployment")
    found = {named} if isinstance(named, str) else set()
    # The decision model binding is what a comparison varies.
    children = (v for k, v in node.items() if k != "decision_model")
    return found.union(*map(_named_deployments, children))


def _decision_deployment(config: dict[str, Any]) -> str:
    system = (_catalog(config).get("system") or {}).get("decision_model") or {}
    return system.get("deployment") or "primary"


def backend_bindings(config: dict[str, Any]) -> str:
    providers = config.get("providers") or {}
    deployments = _catalog(config).get("deployments") or {}
    models = []
    for model in providers.get("models") or []:
        kept = {k: v for k, v in model.items() if k not in IGNORED_MODEL_KEYS}
        kept["backend_refs"] = _without_secrets(model.get("backend_refs") or [])
        models.append(kept)
    # A rule naming the decision deployment still follows the switch; a provider
    # model naming it is a backend.
    pending = list(_named_deployments(config) - {_decision_deployment(config)})
    pending += _named_deployments(providers.get("models") or [])
    used: dict[str, Any] = {}
    while pending:
        name = pending.pop()
        if name not in used:
            deployment = deployments.get(name) or {}
            used[name] = _without_secrets(deployment)
            pending += deployment.get("fallbacks") or []
    model_refs = _model_refs({k: v for k, v in config.items() if k != "global"})
    return _digest(
        {
            "defaults": providers.get("defaults"),
            "models": sorted(models, key=lambda model: str(model.get("name"))),
            "deployments": used,
            "model_refs": sorted(model_refs, key=lambda ref: json.dumps(ref[0])),
        }
    )


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _get(router_url: str, path: str) -> tuple[int | None, dict[str, Any]]:
    try:
        status, payload = http_json(
            "GET", normalize_router_url(router_url) + path, timeout_seconds=10.0
        )
    except (RuntimeError, OSError, ValueError, HTTPException):
        return None, {}
    return status, (
        payload if status == HTTPStatus.OK and isinstance(payload, dict) else {}
    )


def served_decision_model(
    config: dict[str, Any], router_url: str
) -> dict[str, str | None]:
    """The repo and revision the router serves as the decision model right now.

    The router's inventory is the evidence, not the config file, which can name
    a different model than the one that answered.
    """
    name = _decision_deployment(config)
    deployment = (_catalog(config).get("deployments") or {}).get(name) or {}
    if deployment.get("fallbacks"):
        print(
            f"warning: decision model deployment {name!r} has fallbacks, so any "
            "of them may have answered; `compare` will refuse this report",
            file=sys.stderr,
        )
        return {"repo": None, "revision": None}
    status, payload = _get(router_url, INVENTORY_PATH)
    listed = payload.get("deployments")
    found = [
        item
        for item in (listed if isinstance(listed, list) else [])
        if isinstance(item, dict) and item.get("name") == name
    ]
    served = found[0] if status == HTTPStatus.OK and len(found) == 1 else {}
    if served.get("ready") is not True:
        served = {}
    repo, revision = _text(served.get("repo")), _text(served.get("revision"))
    if not repo or not revision:
        print(
            f"warning: no served repo and revision for decision model deployment "
            f"{name!r} (inventory status {status}); `compare` will refuse this report",
            file=sys.stderr,
        )
    return {"repo": repo, "revision": revision}


def read_router(router_url: str) -> dict[str, Any]:
    """What the router serves right now, read from the router itself.

    A local recipe bundle can differ from the deployed config, so it is not used.
    """
    _, state = _get(router_url, CONFIG_HASH_PATH)
    config_hash = _text(state.get("active_runtime_hash"))
    config: dict[str, Any] = {}
    if state.get("activation_status") == "active" and config_hash:
        _, config = _get(router_url, CONFIG_PATH)
    if not config:
        print(
            "warning: cannot read the router's active config; "
            "`compare` will refuse this report",
            file=sys.stderr,
        )
        unknown = {"repo": None, "revision": None}
        return {
            "config_hash": None,
            "backend_bindings": None,
            "decision_model": unknown,
        }
    return {
        "config_hash": config_hash,
        "backend_bindings": backend_bindings(config),
        "decision_model": served_decision_model(config, router_url),
    }


def build_provenance(
    probes: list[Probe],
    rows: list[dict[str, Any]],
    router_url: str,
    before: dict[str, Any],
) -> dict[str, Any]:
    """`before` is read_router() taken before the probes ran."""
    served = read_router(router_url)
    answered = {
        (row.get("raw_response") or {}).get("config_hash")
        for row in rows
        if not row.get("error")
    }
    if served != before or not answered <= {before["config_hash"]}:
        # An unread config was already reported and did not "change".
        if before["config_hash"]:
            print(
                "warning: the router's config or decision model changed during "
                "the run; `compare` will refuse this report",
                file=sys.stderr,
            )
        served = {
            "backend_bindings": None,
            "decision_model": {"repo": None, "revision": None},
        }
    return {
        "decision_model": served["decision_model"],
        "backend_bindings": served["backend_bindings"],
        # Every declared probe, so a row that never ran is still reported.
        "probe_inputs": {
            probe.probe_id: _digest(_build_request_payload(probe)) for probe in probes
        },
    }


def merge_provenance(reports: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Join probe-shard provenance; None if any shard lacks it or disagrees."""
    parts = [report.get("provenance") for report in reports]
    if not all(parts):
        return None
    shared = [
        (
            report["inventory"].get("identity"),
            part["decision_model"],
            part["backend_bindings"],
        )
        for report, part in zip(reports, parts, strict=True)
    ]
    if any(item != shared[0] for item in shared):
        return None
    inputs: dict[str, str] = {}
    for part in parts:
        for probe_id, digest in part["probe_inputs"].items():
            if inputs.setdefault(probe_id, digest) != digest:
                return None
    return {**parts[0], "probe_inputs": inputs}


def _valid_row(row: Any) -> bool:
    """Only plain strings may reach the summary, never a nested object."""
    signals = row.get("matched_signals") or {}
    return (
        isinstance(row["id"], str)
        and all(isinstance(row.get(key), (str, type(None))) for key in ROW_TEXT)
        and isinstance(signals, dict)
        and all(
            isinstance(names, list) and all(isinstance(name, str) for name in names)
            for names in signals.values()
        )
    )


def _load_report(path: Path) -> dict[str, Any]:
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
        identity = report["inventory"]["identity"]
        rows = report["evaluation"]["results"]
        valid = isinstance(identity["id"], str) and all(map(_valid_row, rows))
    except (KeyError, TypeError, AttributeError, ValueError, RecursionError) as exc:
        # str, not repr: a decode error's repr carries the file's bytes.
        raise ValueError(
            f"{path} is not an evaluation report: {type(exc).__name__}: {exc}"
        ) from exc
    if not valid:
        raise ValueError(f"{path} has a recipe id or result row of the wrong type")
    return report


def _check_shards(path: Path, report: dict[str, Any]) -> None:
    """A rerun of some shards leaves the older merged report behind."""
    shards = [
        row
        for shard in path.parent.glob("shards/*/eval-report.json")
        for row in _load_report(shard)["evaluation"]["results"]
    ]
    merged = report["evaluation"]["results"]

    def key(row: dict[str, Any]) -> str:
        return json.dumps(row, sort_keys=True)

    if shards and sorted(map(key, shards)) != sorted(map(key, merged)):
        raise ValueError(
            f"{path} does not match its shards. If the shards are newer, run "
            "`report`; if this file is a newer full run, pass the file itself, "
            "because `report` overwrites it"
        )


def load_reports(root: Path) -> dict[str, dict[str, Any]]:
    """Read a report file, a recipe's report directory or a whole report tree."""
    if root.is_file():
        paths = [root]
    elif (root / "eval-report.json").is_file():
        paths = [root / "eval-report.json"]
    else:
        # `report-all` puts each source's recipes one level down, in recipes/.
        layouts = ("", "recipes/")
        paths = sorted(
            path for at in layouts for path in root.glob(f"{at}*/eval-report.json")
        )
        for at in layouts:
            for shards in sorted(root.glob(f"{at}*/shards")):
                if not (shards.parent / "eval-report.json").is_file():
                    raise ValueError(f"{shards} is unmerged; run `report` first")
    if not paths:
        raise ValueError(f"no eval-report.json found at {root}")
    reports: dict[str, dict[str, Any]] = {}
    for path in paths:
        report = _load_report(path)
        if path != root:
            _check_shards(path, report)
        recipe = report["inventory"]["identity"]["id"]
        if recipe in reports:
            raise ValueError(f"{root} holds two reports for recipe {recipe}")
        reports[recipe] = report
    return reports


def _complete(report: dict[str, Any]) -> bool:
    try:
        provenance = report["provenance"]
        model = provenance["decision_model"]
        return bool(
            _text(report["inventory"]["identity"].get("version"))
            and _text(model["repo"])
            and _text(model["revision"])
            and DIGEST.fullmatch(provenance["backend_bindings"])
            and isinstance(provenance["probe_inputs"], dict)
            and provenance["probe_inputs"]
        )
    except (KeyError, TypeError):
        return False


def _incompatibility(base: dict[str, Any], candidate: dict[str, Any]) -> list[str]:
    sides = (base, candidate)
    if not all(map(_complete, sides)):
        return ["missing_provenance"]
    versions = [side["inventory"]["identity"]["version"] for side in sides]
    bindings = [side["provenance"]["backend_bindings"] for side in sides]
    reasons = []
    if versions[0] != versions[1]:
        reasons.append("recipe_version_differs")
    if bindings[0] != bindings[1]:
        reasons.append("backend_bindings_differ")
    return reasons


def _exclusion(
    probe_id: str,
    rows: list[list[dict[str, Any]]],
    inputs: list[dict[str, Any]],
) -> str | None:
    if any(len(side) > 1 for side in rows):
        return "ambiguous"
    if not any(rows):
        return "missing_in_both"
    for side, name in zip(rows, ("base", "candidate"), strict=True):
        if not side:
            return f"missing_in_{name}"
    pair = [rows[0][0], rows[1][0]]
    if any(row.get("error") for row in pair):
        return "request_error"
    # A row the evaluator did not finish writing says nothing about agreement.
    if not all(
        all(isinstance(row.get(key), str) for key in ROW_TEXT)
        and all(isinstance(row.get(key), bool) for key in ROW_FLAGS)
        and isinstance(row.get("matched_signals"), dict)
        for row in pair
    ):
        return "incomplete_row"
    if any(row["signal_errors_matched"] is False for row in pair):
        return "signal_error"
    if any(row.get("recipe_matched") is False for row in pair) or pair[0].get(
        "actual_recipe"
    ) != pair[1].get("actual_recipe"):
        return "recipe_mismatch"
    if any(row["model_matched"] is False for row in pair):
        return "entrypoint_mismatch"
    digests = [str(side.get(probe_id)) for side in inputs]
    if not DIGEST.fullmatch(digests[0]) or digests[0] != digests[1]:
        return "changed_input"
    return None


def _signals(row: dict[str, Any]) -> set[str]:
    matched = row.get("matched_signals") or {}
    return {f"{family}:{name}" for family, names in matched.items() for name in names}


def _backend(row: dict[str, Any]) -> str | None:
    """The backend this row chose, or None if it did not validly choose one."""
    if (
        row.get("selection_status") not in CONCRETE_STATUSES
        or row.get("selection_structure_matched") is not True
    ):
        return None
    return _text(row.get("selected_model"))


def _compare_pair(
    base: dict[str, Any], candidate: dict[str, Any], totals: Counter[str]
) -> tuple[str, dict[str, Any] | None]:
    """The backend outcome, and the differences if the pair has any."""
    pair = (base, candidate)
    decision = [row.get("actual_decision") for row in pair]
    status = [row.get("selection_status") for row in pair]
    backend = [_backend(row) for row in pair]
    signals = [_signals(row) for row in pair]
    identified = all(backend)
    if not identified:
        outcome = "unidentified"
    else:
        outcome = "changed" if backend[0] != backend[1] else "unchanged"
    differs = {
        "decision_changed": decision[0] != decision[1],
        "signals_changed": signals[0] != signals[1],
        "selection_status_changed": status[0] != status[1],
    }
    totals.update(name for name, changed in differs.items() if changed)
    totals.update(("compared", f"backend_{outcome}"))
    if not any(differs.values()) and outcome != "changed":
        return outcome, None
    return outcome, {
        "decision": decision,
        "signals": {
            "added": sorted(signals[1] - signals[0]),
            "removed": sorted(signals[0] - signals[1]),
        },
        "selection_status": status,
        "backend": backend if identified else None,
    }


def compare_reports(
    base: dict[str, dict[str, Any]], candidate: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    totals: Counter[str] = Counter()
    changes, excluded, incompatible, decision_models = [], [], [], {}
    backends: dict[str, list[dict[str, str]]] = {"unchanged": [], "unidentified": []}
    for recipe in sorted(base.keys() | candidate.keys()):
        sides = [base.get(recipe), candidate.get(recipe)]
        if all(sides):
            reasons = _incompatibility(*sides)
            if reasons:
                incompatible.append({"recipe": recipe, "reasons": reasons})
                continue
            decision_models[recipe] = [
                {
                    key: side["provenance"]["decision_model"][key]
                    for key in ("repo", "revision")
                }
                for side in sides
            ]
        grouped: list[dict[str, list[dict[str, Any]]]] = [{}, {}]
        inputs: list[dict[str, Any]] = [{}, {}]
        for side, group, digests in zip(sides, grouped, inputs, strict=True):
            if not side:
                continue
            for row in side["evaluation"]["results"]:
                group.setdefault(row["id"], []).append(row)
            # A one-sided recipe skips the provenance check, so it may hold junk.
            provenance = side.get("provenance")
            if isinstance(provenance, dict):
                declared = provenance.get("probe_inputs")
                digests.update(declared if isinstance(declared, dict) else {})
        # Declared probes too: a row lost on both sides must still be named.
        for probe_id in sorted(set().union(*grouped, *inputs)):
            rows = [group.get(probe_id, []) for group in grouped]
            key = {"recipe": recipe, "id": probe_id}
            reason = _exclusion(probe_id, rows, inputs)
            if reason:
                excluded.append({**key, "reason": reason})
                continue
            outcome, change = _compare_pair(rows[0][0], rows[1][0], totals)
            if outcome in backends:
                backends[outcome].append(key)
            if change:
                changes.append({**key, **change})
    return {
        "totals": {name: totals[name] for name in TOTALS},
        "decision_models": decision_models,
        "changes": changes,
        "backends": backends,
        "excluded": excluded,
        "incompatible": incompatible,
    }
