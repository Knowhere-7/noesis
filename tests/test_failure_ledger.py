"""Truth contracts for Noesis' public failure disclosure.

The failure ledger is part of the security surface: claims must remain tied
to evidence, repaired findings must name their regression coverage, and open
findings must remain executable rather than disappearing into prose.
"""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path
import re

import pytest

from noesis.governor.authority import (
    AuthorRecord,
    StaticAuthorityResolver,
    WritePermission,
)
from noesis.schema import Fact, RetrievalState
from noesis.vault.sqlite_backend import SQLiteBackend
from noesis.vault.store import MemoryStore


ROOT = Path(__file__).resolve().parents[1]
LEDGER_PATH = ROOT / "evidence" / "failure-ledger.json"
FAILURE_ID = re.compile(r"^NOE-F-\d{3}$")
COMMIT_ID = re.compile(r"^[0-9a-f]{40}$")


def test_public_failure_ledger_is_complete_and_traceable():
    data = json.loads(LEDGER_PATH.read_text(encoding="utf-8"))

    assert data["schema_version"] == "1.0"
    assert data["policy"]["append_only"] is True
    assert data["policy"]["renumbering_forbidden"] is True
    assert data["policy"]["deletion_forbidden"] is True

    entries = data["entries"]
    ids = [entry["id"] for entry in entries]
    assert ids
    assert len(ids) == len(set(ids))
    assert all(FAILURE_ID.fullmatch(failure_id) for failure_id in ids)
    assert ids == sorted(ids, key=lambda value: int(value.rsplit("-", 1)[1]))

    required = {
        "id",
        "title",
        "discovered_at",
        "discovered_by",
        "review_class",
        "disclosure_scope",
        "severity",
        "status",
        "affected_claim",
        "affected_versions",
        "root_cause",
        "observed_impact",
        "evidence",
        "resolution",
        "fixed_by_commit",
        "regression_tests",
        "residual_risk",
        "history",
    }
    valid_statuses = {"open", "fixed", "mitigated", "accepted_limitation"}
    valid_scopes = {"released", "development_only", "claim_correction"}
    valid_reviews = {
        "external_adversarial",
        "first_party_adversarial",
        "first_party_benchmark",
        "first_party_development",
    }

    for entry in entries:
        assert required <= entry.keys(), entry["id"]
        date.fromisoformat(entry["discovered_at"])
        assert entry["status"] in valid_statuses
        assert entry["disclosure_scope"] in valid_scopes
        assert entry["review_class"] in valid_reviews
        assert entry["affected_claim"].strip()
        assert entry["root_cause"].strip()
        assert entry["observed_impact"].strip()
        assert entry["evidence"]
        assert entry["history"]
        assert entry["history"][-1]["status"] == entry["status"]

        for event in entry["history"]:
            date.fromisoformat(event["at"])
            assert event["status"] in valid_statuses
            assert event["note"].strip()

        for evidence_ref in entry["evidence"]:
            if evidence_ref.startswith("path:"):
                evidence_path = ROOT / evidence_ref.removeprefix("path:")
                assert evidence_path.exists(), (
                    f"{entry['id']} points to missing evidence {evidence_path}"
                )
            else:
                assert evidence_ref.startswith("git:"), (
                    f"{entry['id']} has an untyped evidence reference"
                )

        if entry["status"] == "fixed":
            assert COMMIT_ID.fullmatch(entry["fixed_by_commit"])
            assert entry["regression_tests"]
            assert entry["resolution"].strip()
        else:
            assert entry["fixed_by_commit"] is None

    limitations = data["current_limitations"]
    limitation_ids = [item["id"] for item in limitations]
    assert len(limitation_ids) == len(set(limitation_ids))
    assert all(item["statement"].strip() for item in limitations)


def test_no_unresolved_limitation_claims_a_fixed_finding_is_open():
    """The evidence pack must not contradict its own ledger.

    On 2026-08-03 Lumo, reading this pack for the first time, reported NOE-F-026
    as open. It was right about the pack and wrong about the code: the entry had
    recorded "status": "fixed" since 339ecb6, while current_limitations still
    asserted "NOE-F-026 remains open". The audit manifest was stale in the same
    direction, still claiming "98 passed, 1 expected failure" for a reproducer
    that had been promoted to passing.

    That is worse than a stale number. current_limitations is the section an
    external validator trusts most, because it is the self-declared list of what
    is still broken. One false entry there means a reviewer cannot tell which
    claims were checked against the code and which were inherited — which makes
    the whole pack unusable as evidence, whatever else is accurate in it.

    So: a limitation may keep naming a fixed finding ONLY once it carries a
    status transition. Ledger law is that a repair appends a transition rather
    than erasing the failure, so deletion is not the remedy here.
    """
    data = json.loads(LEDGER_PATH.read_text(encoding="utf-8"))
    fixed = {
        entry["id"] for entry in data["entries"]
        if entry.get("status") == "fixed"
    }
    offenders = [
        item["id"] for item in data["current_limitations"]
        if item.get("status") != "resolved"
        and any(fid in item.get("statement", "") for fid in fixed)
    ]
    assert not offenders, (
        f"current_limitations still assert an open finding the ledger records as "
        f"fixed: {offenders}. Either the finding is not actually fixed, or the "
        f"limitation needs a status transition."
    )


def test_public_documents_link_and_acknowledge_the_failure_ledger():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    benchmark_readme = (
        ROOT / "benchmarks" / "README.md"
    ).read_text(encoding="utf-8")
    ledger = (ROOT / "FAILURE_LEDGER.md").read_text(encoding="utf-8")

    assert "[Failure ledger](FAILURE_LEDGER.md)" in readme
    assert "[public failure ledger](../FAILURE_LEDGER.md)" in benchmark_readme
    assert "NOE-F-026" in ledger
    assert "does not enforce a changed value" in ledger


def test_candidate_promotion_requires_value_to_change(tmp_path):
    """NOE-F-026 regression guard — was a strict xfail until repaired.

    The reproducer is retained verbatim and promoted from expected-failure to
    passing, per ledger law: a repair appends a status transition, it does not
    erase the failure.
    """
    memory_path = str(tmp_path / "memory.db")
    authority = StaticAuthorityResolver(
        [
            AuthorRecord(
                author_id="collector",
                trust=0.7,
                permissions=frozenset({WritePermission.WRITE_MEMORY}),
                namespaces=frozenset({"audit"}),
            ),
            AuthorRecord(
                author_id="reviewer",
                trust=1.0,
                permissions=frozenset(
                    {WritePermission.PROMOTE_CANDIDATE}
                ),
                namespaces=frozenset({"audit"}),
            ),
        ]
    )
    collector = MemoryStore(
        SQLiteBackend(memory_path),
        namespace="audit",
        author_id="collector",
        authority=authority,
    )
    reviewer = MemoryStore(
        SQLiteBackend(memory_path),
        namespace="audit",
        author_id="reviewer",
        authority=authority,
    )

    try:
        raw_value = "Build 4421 completed successfully."
        _r = collector.write(
            Fact(key="intake.build", value=raw_value)
        )
        accepted, _ = _r.stored, _r.reason
        assert accepted is True
        candidate = collector.get("intake.build")
        assert candidate.retrieval_state == RetrievalState.CANDIDATE

        promoted, _ = reviewer.promote_candidate(
            candidate.id,
            approved_value=raw_value,
            rationale="Reviewed source.",
        )

        assert promoted is False
        assert (
            reviewer.get("intake.build").retrieval_state
            == RetrievalState.CANDIDATE
        )
    finally:
        collector.backend.close()
        reviewer.backend.close()


# ---------------------------------------------------------------------------
# Status sync: README and FAILURE_LEDGER.md must agree with the JSON ledger.
#
# 2026-12-03: the README still called NOE-F-026 an "open contract gap" four
# months after 339ecb6 repaired it and the ledger recorded the repair. Same
# pattern as the 2026-08-03 current_limitations drift above: hand-maintained
# prose outlived the status it described. These checks make that drift fail
# the suite instead of waiting for a reader to notice it.
#
# They catch STATUS drift only. Text that agrees on status but is wrong in
# some other way is still a reviewer's job.
# ---------------------------------------------------------------------------

TABLE_STATUS = {
    "fixed": {"Fixed", "Fixed structurally"},
    "open": {"Open"},
    "mitigated": {"Mitigated"},
    "accepted_limitation": {"Accepted limitation"},
}
INDEX_ROW = re.compile(r"^\|\s*(NOE-F-\d{3})\s*\|(?:[^|]*\|){3}\s*([^|]+?)\s*\|", re.M)
COUNT_ROW = re.compile(r"^\|\s*(Fixed|Open)\s*\|\s*(\d+)\s*\|", re.M)
MENTION = re.compile(r"NOE-F-\d{3}")
# Language that describes a finding as still broken.
OPEN_CLAIM = re.compile(
    r"\bopen\b|\bgaps?\b|\bunrepaired\b|\bunfixed\b|\bnot yet (fixed|repaired)\b"
    r"|\bremains? (open|broken|unfixed)\b",
    re.I,
)


def ledger_statuses(data: dict) -> dict:
    return {entry["id"]: entry["status"] for entry in data["entries"]}


def index_table_drift(statuses: dict, ledger_md: str) -> list:
    """IDs whose FAILURE_LEDGER.md index row disagrees with the JSON ledger."""
    rows = dict(INDEX_ROW.findall(ledger_md))
    drift = [fid for fid in statuses if fid not in rows]
    drift += [fid for fid in rows if fid not in statuses]
    drift += [
        fid for fid, status in statuses.items()
        if fid in rows and rows[fid] not in TABLE_STATUS.get(status, set())
    ]
    return sorted(set(drift))


def count_table_drift(statuses: dict, ledger_md: str) -> list:
    """Rows of the 'Current status' table that miscount the JSON ledger."""
    counts = {name: int(n) for name, n in COUNT_ROW.findall(ledger_md)}
    actual = {
        "Fixed": sum(1 for s in statuses.values() if s == "fixed"),
        "Open": sum(1 for s in statuses.values() if s == "open"),
    }
    return sorted(k for k in actual if counts.get(k) != actual[k])


def stale_open_claims(statuses: dict, prose: str) -> list:
    """Fixed findings that a paragraph of prose still describes as open."""
    offenders = []
    for paragraph in re.split(r"\n\s*\n", prose):
        ids = set(MENTION.findall(paragraph))
        fixed_here = [fid for fid in ids if statuses.get(fid) == "fixed"]
        if fixed_here and OPEN_CLAIM.search(paragraph):
            offenders.extend(fixed_here)
    return sorted(set(offenders))


def _live():
    data = json.loads(LEDGER_PATH.read_text(encoding="utf-8"))
    return (
        ledger_statuses(data),
        (ROOT / "FAILURE_LEDGER.md").read_text(encoding="utf-8"),
        (ROOT / "README.md").read_text(encoding="utf-8"),
    )


def test_ledger_index_table_matches_json_status():
    statuses, ledger_md, _ = _live()
    drift = index_table_drift(statuses, ledger_md)
    assert not drift, f"FAILURE_LEDGER.md index disagrees with the JSON ledger: {drift}"


def test_ledger_status_counts_match_json():
    statuses, ledger_md, _ = _live()
    drift = count_table_drift(statuses, ledger_md)
    assert not drift, f"'Current status' counts disagree with the JSON ledger: {drift}"


def test_readme_does_not_call_a_fixed_finding_open():
    statuses, _, readme = _live()
    offenders = stale_open_claims(statuses, readme)
    assert not offenders, (
        f"README describes findings as open that the ledger records as fixed: "
        f"{offenders}. Either the repair claim is false (a code finding) or the "
        f"README is stale (a docs fix)."
    )


# Negative controls: each check must fail on a deliberately desynced copy,
# or a green run proves nothing.

def test_negative_control_index_desync_is_caught():
    statuses, ledger_md, _ = _live()
    fid = next(f for f, s in statuses.items() if s == "fixed")
    broken = re.sub(
        rf"^(\|\s*{fid}\s*\|(?:[^|]*\|){{3}}\s*)[^|]+?(\s*\|)",
        r"\1Open\2", ledger_md, count=1, flags=re.M,
    )
    assert broken != ledger_md
    assert index_table_drift(statuses, broken) == [fid]


def test_negative_control_count_desync_is_caught():
    statuses, ledger_md, _ = _live()
    broken = re.sub(r"^(\|\s*Open\s*\|\s*)\d+", r"\g<1>99", ledger_md, count=1, flags=re.M)
    assert broken != ledger_md
    assert count_table_drift(statuses, broken) == ["Open"]


def test_negative_control_stale_readme_claim_is_caught():
    statuses = {"NOE-F-900": "fixed", "NOE-F-901": "open"}
    stale = "The approved value need not change; that open gap is NOE-F-900."
    honest = "Promotion now requires a restatement (NOE-F-900)."
    still_open = "This remains open as NOE-F-901."
    assert stale_open_claims(statuses, stale) == ["NOE-F-900"]
    assert stale_open_claims(statuses, honest) == []
    assert stale_open_claims(statuses, still_open) == []


# ---------------------------------------------------------------------------
# Origin counts are not verified (Ghost's ruling, 2026-12-03).
#
# The Murmuration figures quoted as design provenance (1,000 agents, 236
# survivors, 54,000 ticks, Gini 0.829, faith 0.92) have no surviving run
# record. The only artifact is reference/engine-bay-gemini.html, a static
# dashboard mock-up showing "Active Nodes 236" and "TICK 54118". The two
# documents also used 236 for different things (survivors of 1,000 vs. the
# whole population). Any paragraph that cites these figures must say they
# are not verified, so a future copy cannot quietly promote them to fact.
# ---------------------------------------------------------------------------

ORIGIN_FIGURE = re.compile(r"\b236\b|\b1,000 agents\b|\b54,000 ticks\b|\bGini 0\.829\b")
NOT_VERIFIED = re.compile(r"not verified", re.I)


def unverified_origin_paragraphs(text: str) -> list:
    """Paragraphs citing an origin figure without saying it is not verified."""
    return [
        p.strip()[:80] for p in re.split(r"\n\s*\n", text)
        if ORIGIN_FIGURE.search(p) and not NOT_VERIFIED.search(p)
    ]


def test_origin_counts_are_marked_not_verified():
    offenders = {}
    for name in ("README.md", "PRODUCT_ANCHOR.md"):
        found = unverified_origin_paragraphs((ROOT / name).read_text(encoding="utf-8"))
        if found:
            offenders[name] = found
    assert not offenders, f"origin figures cited without 'not verified': {offenders}"


def test_origin_counts_gap_is_disclosed():
    data = json.loads(LEDGER_PATH.read_text(encoding="utf-8"))
    ledger_md = (ROOT / "FAILURE_LEDGER.md").read_text(encoding="utf-8")
    assert any("origin" in gap.lower() and "236" in gap for gap in data["disclosure_gaps"])
    gaps = ledger_md.split("## Evidence gaps", 1)[1]
    assert "236" in gaps


def test_negative_control_unmarked_origin_figure_is_caught():
    assert unverified_origin_paragraphs("236 agents reached consensus.") == ["236 agents reached consensus."]
    assert unverified_origin_paragraphs("236 agents (not verified) reached consensus.") == []
    assert unverified_origin_paragraphs("Suite: 2360 passed.") == []
