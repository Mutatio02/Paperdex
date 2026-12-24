from __future__ import annotations

import json
import os
from pathlib import Path
import re
import time
import unittest
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


BASE_URL = os.getenv("PAPERDEX_LIVE_URL", "").rstrip("/")
GOLDEN = Path(__file__).parents[1] / "quality" / "golden_papers.json"
REPORT = Path(__file__).parents[2] / "runtime" / "quality_report.json"
FILTER_IDS = {
    item.strip()
    for item in os.getenv("PAPERDEX_LIVE_IDS", "").split(",")
    if item.strip()
}
CHECK_RELATED = os.getenv("PAPERDEX_CHECK_RELATED", "").casefold() in {"1", "true", "yes"}
CHECK_CITATIONS = os.getenv("PAPERDEX_CHECK_CITATIONS", "").casefold() in {"1", "true", "yes"}


@unittest.skipUnless(
    BASE_URL,
    "set PAPERDEX_LIVE_URL to run the 50-paper external quality matrix",
)
class LiveAIPaperMatrixTests(unittest.TestCase):
    """Opt-in title-to-workspace quality check against manually sourced facts."""

    PRIMARY_SOURCES = {"hugging_face", "semantic_scholar", "openreview", "papers_with_code"}

    def test_golden_papers_complete_the_workspace_flow(self) -> None:
        papers = json.loads(GOLDEN.read_text(encoding="utf-8"))
        if FILTER_IDS:
            papers = [item for item in papers if item["arxiv_id"] in FILTER_IDS]
        results: list[dict[str, object]] = []
        failures: list[str] = []
        verified_repository_total = 0
        verified_repository_correct = 0
        expected_repository_found = 0
        expected_repository_total = 0
        expected_repository_candidate_found = 0
        primary_repository_total = 0
        primary_repository_correct = 0
        expected_primary_repository_found = 0
        repository_papers_with_candidates = 0
        repository_papers_cross_confirmed = 0
        repository_state_counts: dict[str, int] = {}
        repository_source_counts: dict[str, int] = {}
        media_total = 0
        media_available = 0
        expected_presentations = 0
        found_presentations = 0
        conference_metadata_total = 0
        conference_metadata_correct = 0
        wrong_primary_conference = 0
        hf_artifact_total = 0
        invalid_hf_artifact_total = 0
        citation_checks = 0
        citation_checks_passed = 0
        related_checks = 0
        related_with_results = 0
        related_items_total = 0
        related_consensus_items = 0
        related_partial_provider_checks = 0
        related_latencies: list[float] = []
        latencies: list[float] = []
        for golden in papers:
            title = golden["title"]
            result: dict[str, object] = {"title": title, "checks": {}}
            started_at = time.perf_counter()
            try:
                resolved = self._json_request("/api/papers/resolve", {"title": title})
                candidate = next(
                    (
                        item
                        for item in resolved["candidates"]
                        if item["arxiv_id"] == golden["arxiv_id"]
                    ),
                    None,
                )
                self.assertIsNotNone(candidate, f"expected arXiv {golden['arxiv_id']}")
                result["checks"]["identity"] = True

                workspace = self._json_request(
                    "/api/workspaces",
                    {
                        "title": candidate["title"],
                        "arxiv_id": candidate["arxiv_id"],
                        "doi": candidate.get("doi"),
                        "metadata": {
                            key: candidate.get(key)
                            for key in (
                                "authors", "abstract", "published_at", "updated_at",
                                "pdf_url", "primary_category", "categories", "arxiv_version",
                                "comment", "journal_ref",
                            )
                        },
                    },
                )
                context_id = workspace["paper"]["context_id"]
                stream = self._text_request(f"/api/workspaces/{context_id}/refresh/events")
                self.assertIn("event: workspace.completed", stream)
                result["checks"]["completed"] = True

                terminal_sources = {
                    payload["source"]
                    for payload in self._event_payloads(stream)
                    if payload.get("source") and payload.get("status") != "started"
                }
                self.assertTrue(self.PRIMARY_SOURCES.issubset(terminal_sources))
                result["checks"]["source_isolation"] = True

                restored = self._get_json(f"/api/workspaces/{context_id}")
                if CHECK_RELATED:
                    related_started = time.perf_counter()
                    related_page = self._get_json(
                        f"/api/workspaces/{context_id}/related?limit=5"
                    )
                    related_latencies.append(time.perf_counter() - related_started)
                    related = related_page.get("related_papers", [])
                    related_checks += 1
                    related_with_results += int(bool(related))
                    related_items_total += len(related)
                    related_consensus_items += sum(
                        int(item.get("consensus_count") or 0) > 1 for item in related
                    )
                    related_partial_provider_checks += int(
                        bool(related_page.get("unavailable_providers"))
                    )
                    related_ids = [item.get("arxiv_id") for item in related]
                    self.assertLessEqual(len(related), 5)
                    self.assertEqual(len(related_ids), len(set(related_ids)))
                    self.assertTrue(
                        all(
                            isinstance(item.get("title"), str)
                            and item["title"].strip()
                            and re.fullmatch(r"\d{4}\.\d{4,5}", item.get("arxiv_id", ""))
                            and item["arxiv_id"] != golden["arxiv_id"]
                            for item in related
                        ),
                        "related papers must be distinct arXiv works that Paperdex can open",
                    )
                    result["checks"]["related_internal_navigation"] = len(related)
                if CHECK_CITATIONS:
                    citation_checks += 1
                    citation_page = self._get_json(
                        f"/api/workspaces/{context_id}/citations?offset=0&limit=15"
                    )
                    citations = citation_page.get("citations", [])
                    self.assertLessEqual(len(citations), 15)
                    self.assertIn(
                        citation_page.get("provider"),
                        {"openalex", "semantic_scholar"},
                    )
                    citation_ids = [item.get("paper_id") for item in citations]
                    self.assertEqual(len(citation_ids), len(set(citation_ids)))
                    self.assertTrue(
                        all(
                            isinstance(item.get("title"), str)
                            and item["title"].strip()
                            and str(item.get("url", "")).startswith("http")
                            for item in citations
                        ),
                        "citation rows must contain a title and a navigable URL",
                    )
                    citation_checks_passed += 1
                    result["checks"]["citation_list"] = len(citations)
                resources = [
                    resource
                    for source in restored["sources"]
                    for resource in source["payload"].get("resources", ())
                ]
                repositories_all = [
                    resource for resource in resources
                    if resource.get("kind") == "repository"
                ]
                repository_papers_with_candidates += int(bool(repositories_all))
                repository_papers_cross_confirmed += int(
                    any(
                        resource.get("metadata", {}).get("verification_state")
                        == "cross_confirmed"
                        for resource in repositories_all
                    )
                )
                for resource in repositories_all:
                    metadata = resource.get("metadata", {})
                    state = str(metadata.get("verification_state") or "unknown")
                    source = str(metadata.get("source") or "unknown")
                    repository_state_counts[state] = repository_state_counts.get(state, 0) + 1
                    repository_source_counts[source] = repository_source_counts.get(source, 0) + 1
                hf_artifacts = [
                    resource
                    for resource in resources
                    if resource.get("kind") in {"model", "dataset", "space"}
                    and resource.get("metadata", {}).get("source") == "hugging_face"
                ]
                invalid_hf_artifacts = [
                    resource
                    for resource in hf_artifacts
                    if not re.match(
                        r"^https://huggingface\.co/[^\s]+$",
                        str(resource.get("url", "")),
                    )
                ]
                hf_artifact_total += len(hf_artifacts)
                invalid_hf_artifact_total += len(invalid_hf_artifacts)
                self.assertFalse(
                    invalid_hf_artifacts,
                    "Hugging Face artifacts must use a canonical huggingface.co URL",
                )
                result["checks"]["hugging_face_artifacts"] = len(hf_artifacts)
                appearances = [
                    appearance
                    for source in restored["sources"]
                    for appearance in source["payload"].get("appearances", ())
                ]
                expected = golden["expected"]
                if not golden.get("evaluation_only"):
                    primary_appearance = self._primary_appearance(appearances)
                    conference_metadata_total += 1
                    if expected.get("venue"):
                        primary_is_correct = bool(
                            primary_appearance
                            and expected["venue"].casefold()
                            in primary_appearance.get("venue", "").casefold()
                            and (
                                expected.get("scope") not in {"Main conference", "Workshop"}
                                or primary_appearance.get("venue_scope") == expected["scope"]
                            )
                        )
                    else:
                        primary_is_correct = primary_appearance is None
                    conference_metadata_correct += int(primary_is_correct)
                    wrong_primary_conference += int(not primary_is_correct)
                expected_repository = expected.get("official_repository")
                if expected_repository:
                    expected_repository_total += 1
                    repositories = [
                        resource
                        for resource in resources
                        if resource.get("kind") == "repository"
                        and resource.get("metadata", {}).get("verification_state")
                        == "cross_confirmed"
                    ]
                    verified_repository_total += len(repositories)
                    correct = [
                        resource
                        for resource in repositories
                        if resource.get("provider_id", "").casefold()
                        == expected_repository.casefold()
                    ]
                    verified_repository_correct += len(correct)
                    expected_repository_found += int(bool(correct))
                    primary_candidates = [
                        resource
                        for resource in repositories_all
                        if resource.get("metadata", {}).get("verification_state")
                        in {"cross_confirmed", "pwc_official"}
                    ]
                    primary_repositories = sorted(
                        primary_candidates,
                        key=lambda resource: (
                            0
                            if resource.get("metadata", {}).get("verification_state")
                            == "cross_confirmed"
                            else 1
                        ),
                    )[:1]
                    primary_repository_total += len(primary_repositories)
                    correct_primary = [
                        resource
                        for resource in primary_repositories
                        if resource.get("provider_id", "").casefold()
                        == expected_repository.casefold()
                    ]
                    primary_repository_correct += len(correct_primary)
                    expected_primary_repository_found += int(bool(correct_primary))
                    official_candidates = [
                        resource
                        for resource in repositories_all
                        if (
                            resource.get("metadata", {}).get("verification_state")
                            == "cross_confirmed"
                            or resource.get("metadata", {}).get("is_official_claim") is True
                        )
                    ]
                    expected_repository_candidate_found += int(
                        any(
                            resource.get("provider_id", "").casefold()
                            == expected_repository.casefold()
                            for resource in official_candidates
                        )
                    )
                    self.assertFalse(
                        [resource for resource in repositories if resource not in correct],
                        "incorrect repository received cross_confirmed status",
                    )
                    self.assertFalse(
                        [
                            resource
                            for resource in primary_repositories
                            if resource not in correct_primary
                        ],
                        "incorrect repository received a primary verification state",
                    )
                media = [
                    resource
                    for resource in resources
                    if resource.get("kind") in {"poster", "video"}
                ]
                media_total += len(media)
                media_available += sum(
                    resource.get("metadata", {}).get("availability") == "available"
                    for resource in media
                )
                self.assertTrue(
                    all(
                        resource.get("metadata", {}).get("verification_state")
                        in {"official_program", "author_linked"}
                        for resource in media
                    ),
                    "media received an unsupported verification state",
                )
                if not golden.get("evaluation_only") and expected.get("venue"):
                    self.assertTrue(
                        any(expected["venue"].casefold() in item["venue"].casefold() for item in appearances),
                        f"missing venue {expected['venue']}",
                    )
                if (
                    not golden.get("evaluation_only")
                    and expected.get("scope") in {"Main conference", "Workshop"}
                ):
                    self.assertTrue(
                        any(item.get("venue_scope") == expected["scope"] for item in appearances),
                        f"missing scope {expected['scope']}",
                    )
                required_appearance = (
                    expected.get("required_appearance")
                    if not golden.get("evaluation_only")
                    else None
                )
                if required_appearance:
                    self.assertTrue(
                        any(
                            required_appearance["venue"].casefold()
                            in item.get("venue", "").casefold()
                            and item.get("venue_scope") == required_appearance["scope"]
                            for item in appearances
                        ),
                        f"missing required appearance {required_appearance}",
                    )
                for presentation in (
                    expected.get("presentations", [])
                    if not golden.get("evaluation_only")
                    else ()
                ):
                    expected_presentations += 1
                    found_presentations += int(
                        any(
                            presentation in item.get("presentation_types", [])
                            for item in appearances
                        )
                    )
                if golden["category"] in {"technical_report", "arxiv_only"}:
                    official = [
                        item
                        for item in appearances
                        if item.get("publication_status") in {"accepted", "published"}
                    ]
                    self.assertFalse(official, "unpublished paper received an official venue")
                result["checks"]["publication"] = True
            except Exception as exc:  # keep the complete matrix report actionable
                result["error"] = str(exc)
                failures.append(f"{title}: {exc}")
            elapsed = round(time.perf_counter() - started_at, 3)
            latencies.append(elapsed)
            result["latency_seconds"] = elapsed
            results.append(result)

        sorted_latencies = sorted(latencies)
        percentile_index = max(
            0,
            min(len(sorted_latencies) - 1, int(len(sorted_latencies) * 0.95) - 1),
        )

        REPORT.parent.mkdir(parents=True, exist_ok=True)
        REPORT.write_text(
            json.dumps(
                {
                    "total": len(results),
                    "passed": len(results) - len(failures),
                    "failed": len(failures),
                    "metrics": {
                        "verified_repository_precision": (
                            verified_repository_correct / verified_repository_total
                            if verified_repository_total else None
                        ),
                        "cross_confirmed_repository_recall_on_labeled_cases": (
                            expected_repository_found / expected_repository_total
                            if expected_repository_total else None
                        ),
                        "official_repository_candidate_recall_on_labeled_cases": (
                            expected_repository_candidate_found / expected_repository_total
                            if expected_repository_total else None
                        ),
                        "primary_repository_precision": (
                            primary_repository_correct / primary_repository_total
                            if primary_repository_total else None
                        ),
                        "primary_repository_recall_on_labeled_cases": (
                            expected_primary_repository_found / expected_repository_total
                            if expected_repository_total else None
                        ),
                        "repository_candidate_coverage": (
                            repository_papers_with_candidates / len(results)
                            if results else None
                        ),
                        "repository_cross_confirmed_coverage": (
                            repository_papers_cross_confirmed / len(results)
                            if results else None
                        ),
                        "repository_state_counts": repository_state_counts,
                        "repository_source_counts": repository_source_counts,
                        "media_link_availability": (
                            media_available / media_total if media_total else None
                        ),
                        "wrong_verified_media": media_total - media_available,
                        "presentation_recall": (
                            found_presentations / expected_presentations
                            if expected_presentations else None
                        ),
                        "conference_metadata_precision": (
                            conference_metadata_correct / conference_metadata_total
                            if conference_metadata_total else None
                        ),
                        "wrong_primary_conference": wrong_primary_conference,
                        "hugging_face_artifact_count": hf_artifact_total,
                        "invalid_hugging_face_artifacts": invalid_hf_artifact_total,
                        "citation_list_success_rate": (
                            citation_checks_passed / citation_checks
                            if citation_checks else None
                        ),
                        "related_result_coverage": (
                            related_with_results / related_checks
                            if related_checks else None
                        ),
                        "related_consensus_item_rate": (
                            related_consensus_items / related_items_total
                            if related_items_total else None
                        ),
                        "related_partial_provider_rate": (
                            related_partial_provider_checks / related_checks
                            if related_checks else None
                        ),
                        "related_latency_seconds": {
                            "median": sorted(related_latencies)[len(related_latencies) // 2]
                            if related_latencies else None,
                            "maximum": max(related_latencies) if related_latencies else None,
                        },
                        "latency_seconds": {
                            "median": sorted_latencies[len(sorted_latencies) // 2]
                            if sorted_latencies else None,
                            "p95": sorted_latencies[percentile_index]
                            if sorted_latencies else None,
                            "maximum": max(sorted_latencies) if sorted_latencies else None,
                        },
                    },
                    "results": results,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        if verified_repository_total:
            self.assertGreaterEqual(
                verified_repository_correct / verified_repository_total,
                0.99,
            )
        if expected_repository_total:
            self.assertGreaterEqual(
                expected_repository_candidate_found / expected_repository_total,
                0.80,
            )
        if primary_repository_total:
            self.assertGreaterEqual(
                primary_repository_correct / primary_repository_total,
                0.99,
            )
        if media_total:
            self.assertGreaterEqual(media_available / media_total, 0.95)
            self.assertEqual(media_total - media_available, 0)
        self.assertEqual(invalid_hf_artifact_total, 0)
        if citation_checks:
            self.assertEqual(citation_checks_passed, citation_checks)
        if conference_metadata_total:
            self.assertGreaterEqual(
                conference_metadata_correct / conference_metadata_total,
                0.99,
            )
        self.assertFalse(failures, "\n" + "\n".join(failures))

    @staticmethod
    def _primary_appearance(appearances: list[dict[str, object]]) -> dict[str, object] | None:
        provider_rank = {
            "conference_program": 0,
            "openreview": 1,
            "papers_with_code": 2,
            "dblp": 3,
            "openalex": 4,
        }
        official = [
            item
            for item in appearances
            if item.get("publication_status") in {"accepted", "published"}
        ]
        return min(
            official,
            key=lambda item: (
                1 if item.get("venue_scope") == "Workshop" else 0,
                provider_rank.get(str(item.get("provider")), 5),
            ),
            default=None,
        )

    @staticmethod
    def _event_payloads(stream: str) -> list[dict[str, object]]:
        return [
            json.loads(line.removeprefix("data: "))
            for line in stream.splitlines()
            if line.startswith("data: ")
        ]

    @staticmethod
    def _json_request(path: str, body: dict[str, object]) -> dict[str, object]:
        for attempt in range(3):
            request = Request(
                f"{BASE_URL}{path}",
                data=json.dumps(body).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urlopen(request, timeout=45) as response:
                    return json.load(response)
            except HTTPError as exc:
                if exc.code != 429 or attempt == 2:
                    raise
                retry_after = exc.headers.get("Retry-After")
                delay = min(float(retry_after), 10.0) if retry_after else 3.0
            except (TimeoutError, URLError):
                if attempt == 2:
                    raise
                delay = 2.0 * (attempt + 1)
            time.sleep(delay)
        raise AssertionError("unreachable")

    @staticmethod
    def _get_json(path: str) -> dict[str, object]:
        with urlopen(f"{BASE_URL}{path}", timeout=30) as response:
            return json.load(response)

    @staticmethod
    def _text_request(path: str) -> str:
        with urlopen(f"{BASE_URL}{path}", timeout=90) as response:
            return response.read().decode("utf-8")


if __name__ == "__main__":
    unittest.main()
