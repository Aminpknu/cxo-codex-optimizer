"""Deterministic, advisory post-stage learning (P8).

This module deliberately consumes compact persisted evidence only.  It never
calls a model, treats revalidation as an overlay (not a new run), and never
changes a route.
"""

from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path

from cxo.database import _tier_from_model, connect

POLICY_VERSION = "P8-1"
MIN_SUCCESS_RATE = 0.90
MIN_MATCHED_CASES = 3
STRONG_MATCHED_CASES = 5


def _integer(value: object) -> int:
    assert isinstance(value, int)
    return value


def _number(value: object) -> float:
    return float(value) if isinstance(value, (int, float)) else 0.0


def _effective_outcome(status: object) -> str:
    """Normalize established successful outcome labels without inventing success."""
    return "PASS" if str(status) in {"PASS", "ACCEPT"} else str(status)


def work_proxy(row: dict[str, object]) -> int | None:
    """Return token-work proxy only when all required telemetry is measured."""
    values = ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens")
    if any(not isinstance(row.get(key), int) for key in values):
        return None
    input_tokens = _integer(row["input_tokens"])
    cached = _integer(row["cached_input_tokens"])
    return (
        max(input_tokens - cached, 0)
        + _integer(row["output_tokens"])
        + _integer(row["reasoning_output_tokens"])
    )


def _benchmark_evidence(db_path: Path, project: str) -> list[dict[str, object]]:
    if not db_path.exists():
        return []
    with connect(db_path) as conn:
        rows = conn.execute(
            """SELECT br.*, bc.case_key, bc.prompt_hash, bc.starting_commit,
                      bc.task_class, bc.reasoning_effort AS case_effort,
                      bc.acceptance_json AS frozen_acceptance_json,
                      bc.allowed_files_json AS frozen_allowed_files_json,
                      bc.policy_version AS case_policy
                 FROM benchmark_runs br
                 JOIN benchmark_cases bc ON bc.benchmark_case_id=br.benchmark_case_id
                 JOIN projects p ON p.project_id=bc.project_id
                 WHERE p.name=? ORDER BY br.benchmark_run_id""",
            (project,),
        ).fetchall()
        result: list[dict[str, object]] = []
        for row in rows:
            # A successful overlay changes effective evidence but never makes a second outcome.
            overlay = conn.execute(
                """SELECT revalidation_status FROM benchmark_revalidations
                   WHERE benchmark_run_id=? AND revalidation_status='PASS'
                   ORDER BY benchmark_revalidation_id DESC LIMIT 1""",
                (int(row["benchmark_run_id"]),),
            ).fetchone()
            model_evidence = int(row["event_count"] or 0) > 0 or row["actual_model"] is not None
            stored = str(row["status"])
            effective = (
                "PASS"
                if overlay is not None
                else ("CLI_ERROR" if not model_evidence and stored in {"FAIL", "ERROR"} else stored)
            )
            fingerprint_parts = {
                "case_key": row["case_key"],
                "prompt_hash": row["prompt_hash"],
                "starting_commit": row["starting_commit"],
                "task_class": row["task_class"],
                "reasoning_effort": row["case_effort"],
                "acceptance": row["frozen_acceptance_json"],
                "allowed_files": row["frozen_allowed_files_json"],
                "case_policy": row["case_policy"],
            }
            fingerprint = sha256(json.dumps(fingerprint_parts, sort_keys=True).encode()).hexdigest()
            payload = dict(row)
            payload.update(
                source="benchmark",
                evidence_key=f"benchmark:{row['run_key']}",
                effective_status=effective,
                model_run_evidence=model_evidence,
                fingerprint=fingerprint,
                work_proxy=work_proxy(payload),
            )
            result.append(payload)
    return result


def _supplementary_evidence(db_path: Path, project: str) -> list[dict[str, object]]:
    """Collect non-benchmark outcomes once, retaining their source identity."""
    if not db_path.exists():
        return []
    from cxo.routing import analyze_task, task_class

    result: list[dict[str, object]] = []
    with connect(db_path) as conn:
        stages = conn.execute(
            """SELECT s.external_stage_id, s.objective, s.status, r.model, r.reasoning,
                      v.tests, v.quality_gates_json
                 FROM stages s JOIN projects p ON p.project_id=s.project_id
                 LEFT JOIN runs r ON r.stage_id=s.stage_id
                 LEFT JOIN verification v ON v.stage_id=s.stage_id WHERE p.name=?""",
            (project,),
        ).fetchall()
        for stage in stages:
            tier = _tier_from_model(str(stage["model"]) if stage["model"] is not None else None)
            if tier is None:
                continue
            verified = bool(stage["tests"]) or bool(json.loads(str(stage["quality_gates_json"])))
            status = "PASS" if stage["status"] == "PASS" and verified else str(stage["status"])
            result.append(
                {
                    "source": "stage",
                    "evidence_key": f"stage:{stage['external_stage_id']}",
                    "task_class": task_class(analyze_task(str(stage["objective"]), [])),
                    "case_effort": str(stage["reasoning"] or "unknown"),
                    "normalized_tier": tier,
                    "model_run_evidence": True,
                    "effective_status": status,
                    "work_proxy": None,
                }
            )
        local = conn.execute(
            """SELECT run_key, route_tier, result_status FROM local_runs
               JOIN projects USING(project_id) WHERE projects.name=?""",
            (project,),
        ).fetchall()
        for row in local:
            result.append(
                {
                    "source": "local",
                    "evidence_key": f"local:{row['run_key']}",
                    "task_class": "low-risk-text",
                    "case_effort": "unknown",
                    "normalized_tier": row["route_tier"],
                    "model_run_evidence": True,
                    "effective_status": _effective_outcome(row["result_status"]),
                    "work_proxy": None,
                }
            )
        routes = conn.execute(
            """SELECT decision_key, task_class, effective_tier, outcome_status, outcome_ref
               FROM routing_decisions JOIN projects USING(project_id)
               WHERE projects.name=? AND outcome_status IS NOT NULL""",
            (project,),
        ).fetchall()
        for row in routes:
            # The captured stage is the underlying event and is already represented above.
            if str(row["outcome_ref"] or "").startswith("stage:"):
                continue
            result.append(
                {
                    "source": "route",
                    "evidence_key": f"route:{row['decision_key']}",
                    "task_class": row["task_class"],
                    "case_effort": "unknown",
                    "normalized_tier": row["effective_tier"],
                    "model_run_evidence": True,
                    "effective_status": _effective_outcome(row["outcome_status"]),
                    "work_proxy": None,
                }
            )
    return result


def _empty_profile(project: str, task: str, effort: str) -> dict[str, object]:
    return {
        "project": project,
        "task_class": task,
        "reasoning_effort": effort,
        "evidence_count": 0,
        "per_tier": {},
        "matched_case_count": 0,
        "matched": {},
        "preferred_tier": None,
        "preference_basis": None,
        "confidence": "insufficient",
        "credits_known": False,
        "advisory_only": True,
        "effective_route_changed": False,
    }


def build_learning(db_path: Path, project: str) -> dict[str, object]:
    """Normalize project evidence into compact, conservative task profiles."""
    rows = [*_benchmark_evidence(db_path, project), *_supplementary_evidence(db_path, project)]
    profiles: dict[tuple[str, str], dict[str, object]] = {}
    # Stable keys are deliberately de-duplicated before aggregation.
    seen: set[str] = set()
    for row in rows:
        key = str(row["evidence_key"])
        if key in seen:
            continue
        seen.add(key)
        task, effort, tier = (
            str(row["task_class"]),
            str(row["case_effort"]),
            str(row["normalized_tier"]),
        )
        profile = profiles.setdefault((task, effort), _empty_profile(project, task, effort))
        if not bool(row["model_run_evidence"]):
            continue
        profile["evidence_count"] = _integer(profile["evidence_count"]) + 1
        per_tier = profile["per_tier"]
        assert isinstance(per_tier, dict)
        stat = per_tier.setdefault(
            tier,
            {
                "model_attempts": 0,
                "effective_successes": 0,
                "effective_failures": 0,
                "recent_genuine_failure": False,
                "success_rate": None,
            },
        )
        assert isinstance(stat, dict)
        stat["model_attempts"] = _integer(stat["model_attempts"]) + 1
        status = str(row["effective_status"])
        if status == "PASS":
            stat["effective_successes"] = _integer(stat["effective_successes"]) + 1
        elif status == "FAIL":
            stat["effective_failures"] = _integer(stat["effective_failures"]) + 1
            stat["recent_genuine_failure"] = True
    for profile in profiles.values():
        per_tier = profile["per_tier"]
        assert isinstance(per_tier, dict)
        for stat in per_tier.values():
            assert isinstance(stat, dict)
            completed = _integer(stat["effective_successes"]) + _integer(stat["effective_failures"])
            stat["success_rate"] = (
                _integer(stat["effective_successes"]) / completed if completed else None
            )

    # Match only the same frozen fingerprint and successful telemetry-bearing model outcomes.
    for (task, effort), profile in profiles.items():
        matching = [
            r
            for r in rows
            if str(r["task_class"]) == task
            and str(r["case_effort"]) == effort
            and r["source"] == "benchmark"
            and bool(r["model_run_evidence"])
            and str(r["effective_status"]) == "PASS"
            and r["work_proxy"] is not None
        ]
        by_case: dict[str, dict[str, dict[str, object]]] = {}
        for row in matching:
            by_case.setdefault(str(row["fingerprint"]), {}).setdefault(
                str(row["normalized_tier"]), row
            )
        tiers = sorted({tier for values in by_case.values() for tier in values})
        comparisons: dict[str, dict[str, object]] = {}
        for left_index, left in enumerate(tiers):
            for right in tiers[left_index + 1 :]:
                pairs = [
                    (fingerprint, values[left], values[right])
                    for fingerprint, values in by_case.items()
                    if left in values and right in values
                ]
                if not pairs:
                    continue
                totals = {
                    left: sum(_integer(a["work_proxy"]) for _, a, _ in pairs),
                    right: sum(_integer(b["work_proxy"]) for _, _, b in pairs),
                }
                wins = {
                    left: sum(
                        _integer(a["work_proxy"]) < _integer(b["work_proxy"]) for _, a, b in pairs
                    ),
                    right: sum(
                        _integer(b["work_proxy"]) < _integer(a["work_proxy"]) for _, a, b in pairs
                    ),
                }
                comparison = {
                    "matched_cases": len(pairs),
                    "tiers": [left, right],
                    "aggregate_work_proxy": totals,
                    "pairwise_proxy_wins": wins,
                    "aggregate_latency_seconds": {
                        left: sum(_number(a["duration_seconds"]) for _, a, _ in pairs),
                        right: sum(_number(b["duration_seconds"]) for _, _, b in pairs),
                    },
                    "fingerprints": [fingerprint for fingerprint, _, _ in pairs],
                }
                comparisons[f"{left}|{right}"] = comparison
                profile["matched_case_count"] = max(
                    _integer(profile["matched_case_count"]), len(pairs)
                )
        profile["matched"] = comparisons
        _apply_preference(profile)
    payload = {
        "project": project,
        "policy_version": POLICY_VERSION,
        "profiles": sorted(
            profiles.values(),
            key=lambda item: (str(item["task_class"]), str(item["reasoning_effort"])),
        ),
        "external_call_occurred": False,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    payload["evidence_hash"] = sha256(canonical.encode()).hexdigest()
    return payload


def _apply_preference(profile: dict[str, object]) -> None:
    per_tier = profile["per_tier"]
    matches = profile["matched"]
    assert isinstance(per_tier, dict) and isinstance(matches, dict)
    for comparison in matches.values():
        assert isinstance(comparison, dict)
        left, right = comparison["tiers"]
        assert isinstance(left, str) and isinstance(right, str)
        totals = comparison["aggregate_work_proxy"]
        wins = comparison["pairwise_proxy_wins"]
        assert isinstance(totals, dict) and isinstance(wins, dict)
        preferred = left if _integer(totals[left]) < _integer(totals[right]) else right
        other = right if preferred == left else left
        count = _integer(comparison["matched_cases"])
        reduction = (
            1 - _integer(totals[preferred]) / _integer(totals[other])
            if _integer(totals[other])
            else 0
        )
        preferred_stats, other_stats = per_tier[preferred], per_tier[other]
        assert isinstance(preferred_stats, dict) and isinstance(other_stats, dict)
        healthy = all(
            stat["success_rate"] is not None
            and float(stat["success_rate"]) >= MIN_SUCCESS_RATE
            and not bool(stat["recent_genuine_failure"])
            for stat in (preferred_stats, other_stats)
        )
        enough_wins = _integer(wins[preferred]) * 3 >= count * 2
        if count >= MIN_MATCHED_CASES and healthy and reduction >= 0.10 and enough_wins:
            profile["preferred_tier"] = preferred
            profile["preference_basis"] = "matched-benchmark-work-proxy"
            profile["confidence"] = (
                "strong"
                if count >= STRONG_MATCHED_CASES and _integer(wins[preferred]) == count
                else "provisional"
            )
            return


def refresh_learning(db_path: Path, project: str, dry_run: bool = False) -> dict[str, object]:
    payload = build_learning(db_path, project)
    payload["dry_run"] = dry_run
    payload["persisted"] = False
    if dry_run:
        return payload
    with connect(db_path) as conn:
        project_row = conn.execute(
            "SELECT project_id FROM projects WHERE name=?", (project,)
        ).fetchone()
        if project_row is None:
            conn.execute("INSERT INTO projects(name) VALUES (?)", (project,))
            project_row = conn.execute(
                "SELECT project_id FROM projects WHERE name=?", (project,)
            ).fetchone()
        assert project_row is not None
        cursor = conn.execute(
            """INSERT OR IGNORE INTO learning_snapshots(
                   project_id, policy_version, evidence_hash, payload_json
               )
               VALUES (?, ?, ?, ?)""",
            (
                _integer(project_row["project_id"]),
                POLICY_VERSION,
                payload["evidence_hash"],
                json.dumps(payload, sort_keys=True),
            ),
        )
        payload["persisted"] = cursor.rowcount > 0
    return payload


def latest_learning(db_path: Path, project: str) -> dict[str, object] | None:
    if not db_path.exists():
        return None
    with connect(db_path) as conn:
        row = conn.execute(
            """SELECT ls.payload_json AS payload_json
               FROM learning_snapshots AS ls JOIN projects AS p USING(project_id)
               WHERE p.name=? ORDER BY ls.learning_snapshot_id DESC LIMIT 1""",
            (project,),
        ).fetchone()
    return json.loads(str(row["payload_json"])) if row is not None else None


def learning_history(db_path: Path, project: str, limit: int) -> list[dict[str, object]]:
    if not db_path.exists():
        return []
    with connect(db_path) as conn:
        rows = conn.execute(
            """SELECT ls.policy_version AS policy_version,
                      ls.evidence_hash AS evidence_hash,
                      ls.created_at AS created_at
               FROM learning_snapshots AS ls JOIN projects AS p USING(project_id)
               WHERE p.name=? ORDER BY ls.learning_snapshot_id DESC LIMIT ?""",
            (project, limit),
        ).fetchall()
    return [dict(row) for row in rows]


def learned_preference(
    snapshot: dict[str, object] | None, task: str, effort: str | None
) -> dict[str, object] | None:
    if snapshot is None:
        return None
    profiles = snapshot.get("profiles", [])
    if not isinstance(profiles, list):
        return None
    selected_effort = effort or "medium"
    for profile in profiles:
        if (
            isinstance(profile, dict)
            and profile.get("task_class") == task
            and profile.get("reasoning_effort") == selected_effort
        ):
            return profile
    return None
