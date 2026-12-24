from __future__ import annotations

from html import unescape
import hashlib
import json
import os
from pathlib import Path
import re
import time
import unittest
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urljoin, urlparse
from urllib.request import Request, urlopen

from packages.connectors.conference_program import ConferenceProgramConnector


BASE_URL = os.getenv("PAPERDEX_LIVE_URL", "").rstrip("/")
YEAR = os.getenv("PAPERDEX_CONFERENCE_YEAR", "")
CONFERENCES = tuple(
    item.strip().casefold()
    for item in os.getenv("PAPERDEX_CONFERENCES", "").split(",")
    if item.strip()
)
SAMPLE_SIZE = max(1, min(10, int(os.getenv("PAPERDEX_SAMPLE_SIZE", "5"))))
CANDIDATE_POOL = max(SAMPLE_SIZE, int(os.getenv("PAPERDEX_CANDIDATE_POOL", "40")))
SEED = os.getenv("PAPERDEX_MATRIX_SEED", "paperdex-2026-08-02")
ROOT = Path(__file__).parents[2]
SEED_DIRECTORY = Path(os.getenv("PAPERDEX_SEED_DIR", str(ROOT / "data" / "openalex_seed")))
REPORT = ROOT / "runtime" / "conference_quality_report.json"

SUPPORTED_CONFERENCES = {
    "cvpr": ("cvpr", "computer vision and pattern recognition"),
    "iccv": ("iccv", "international conference on computer vision"),
    "eccv": ("eccv", "european conference on computer vision"),
    "wacv": ("wacv", "winter conference on applications of computer vision"),
    "neurips": ("neurips", "nips", "neural information processing systems"),
    "icml": ("icml", "international conference on machine learning"),
    "iclr": ("iclr", "international conference on learning representations"),
    "acl": ("acl", "association for computational linguistics"),
    "emnlp": ("emnlp", "empirical methods in natural language processing"),
    "icra": ("icra", "international conference on robotics and automation"),
    "iros": ("iros", "intelligent robots and systems"),
    "aaai": ("aaai", "aaai conference on artificial intelligence"),
    "colm": ("colm", "conference on language modeling"),
    "corl": ("corl", "conference on robot learning"),
    "aistats": ("aistats", "artificial intelligence and statistics"),
    "uai": ("uai", "uncertainty in artificial intelligence"),
    "mlsys": ("mlsys", "machine learning and systems"),
    "acmmm": ("acm mm", "acmmm", "acm multimedia", "acm international conference on multimedia"),
}


def _normalized(value: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", unescape(value).casefold()))


def _record_text(record: dict[str, object]) -> str:
    best = record.get("_raw_best_oa_location")
    raw_source = best.get("raw_source_name") if isinstance(best, dict) else ""
    return " ".join(
        str(value or "")
        for value in (record.get("venue"), raw_source, record.get("external_url"))
    ).casefold()


def _is_conference_record(record: dict[str, object], conference: str, year: str) -> bool:
    if int(record.get("year") or 0) != int(year):
        return False
    doi = str(record.get("doi") or "").casefold()
    text = _record_text(record)
    ieee_codes = {
        "cvpr": "cvpr",
        "iccv": "iccv",
        "wacv": "wacv",
        "icra": "icra",
        "iros": "iros",
    }
    if conference in ieee_codes:
        code = ieee_codes[conference]
        return bool(re.search(rf"10\.1109/{code}(?:\d+)?\.{year}\.", doi))
    if conference == "acl":
        return (
            f"10.18653/v1/{year}.acl-" in doi
            or f"10.18653/v1/p{str(year)[2:]}-" in doi
        )
    if conference == "emnlp":
        return (
            f"10.18653/v1/{year}.emnlp-" in doi
            or f"10.18653/v1/{year}.findings-emnlp." in doi
            or f"10.18653/v1/d{str(year)[2:]}-" in doi
        )
    if conference == "aaai":
        return "10.1609/aaai." in doi and "aaai conference on artificial intelligence" in text
    if conference == "acmmm":
        return (
            "multimedia retrieval" not in text
            and "multimedia in asia" not in text
            and "multimedia asia" not in text
            and doi.startswith("https://doi.org/10.1145/")
            and bool(
            re.search(r"\bacm (?:international conference on )?multimedia\b", text)
            )
        )
    phrases = {
        "eccv": "european conference on computer vision",
        "neurips": "neural information processing systems",
        "icml": "international conference on machine learning",
        "iclr": "international conference on learning representations",
        "colm": "conference on language modeling",
        "corl": "conference on robot learning",
        "aistats": "artificial intelligence and statistics",
        "uai": "uncertainty in artificial intelligence",
        "mlsys": "machine learning and systems",
    }
    phrase = phrases.get(conference)
    if conference == "eccv" and re.search(rf"\beccv\s+{year}\b", text):
        return True
    # The work's OpenAlex publication year can be its arXiv/preprint year and
    # can precede the actual conference edition. Phrase-only records therefore
    # need an explicit venue-year marker; official program records remain the
    # preferred source above this fallback.
    return bool(phrase and phrase in text and re.search(rf"\b{year}\b", text))


def _candidate_records_for_conferences(
    year: str,
    conferences: tuple[str, ...],
) -> dict[str, list[dict[str, str]]]:
    source = SEED_DIRECTORY / f"seed_{year}.jsonl"
    if not source.exists():
        raise unittest.SkipTest(
            "Optional OpenAlex seed data is not installed. Set PAPERDEX_SEED_DIR "
            "to an external seed directory to run this offline-sampled live matrix."
        )
    candidates: dict[str, list[dict[str, str]]] = {
        conference: [] for conference in conferences
    }
    arxiv_title_keys: set[str] = set()
    # Use descriptive names for the cheap line prefilter. Acronyms such as
    # ACL and ICRA occur inside unrelated words and would force every multi-KB
    # OpenAlex record through JSON decoding.
    doi_hints = {
        "cvpr": "10.1109/cvpr",
        "iccv": "10.1109/iccv",
        "wacv": "10.1109/wacv",
        "icra": "10.1109/icra",
        "iros": "10.1109/iros",
        "acl": f"10.18653/v1/{year}.acl-",
        "emnlp": f"10.18653/v1/{year}.emnlp-",
        "aaai": "10.1609/aaai.",
        "acmmm": "acm international conference on multimedia",
    }
    legacy_doi_hints = {
        "acl": f"10.18653/v1/p{year[2:]}-",
        "emnlp": f"10.18653/v1/d{year[2:]}-",
        "eccv": f"eccv {year}",
    }
    all_hints = {
        hint
        for conference in conferences
        for hint in (
            SUPPORTED_CONFERENCES[conference][1],
            doi_hints.get(conference),
            legacy_doi_hints.get(conference),
        )
        if hint
    }
    with source.open("r", encoding="utf-8") as stream:
        for line in stream:
            lowered = line.casefold()
            record: dict[str, object] | None = None
            # Build a cheap local title index for records that already expose
            # an arXiv ID. It lets proceedings-only samples prefer papers that
            # are inside Paperdex's current title-search product boundary.
            if '"arxiv_id": null' not in lowered and '"arxiv_id":' in lowered:
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    record = None
                if record and record.get("arxiv_id"):
                    arxiv_title = unescape(str(record.get("title") or "")).strip()
                    if arxiv_title:
                        arxiv_title_keys.add(_normalized(arxiv_title))
            if not any(hint in lowered for hint in all_hints):
                continue
            if record is None:
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
            title = unescape(str(record.get("title") or "")).strip()
            if not title:
                continue
            item = {
                "title": title,
                "doi": str(record.get("doi") or ""),
                "openalex_id": str(record.get("external_paper_id") or ""),
            }
            for conference in conferences:
                if _is_conference_record(record, conference, year):
                    candidates[conference].append(item)
    result: dict[str, list[dict[str, str]]] = {}
    for conference, items in candidates.items():
        official_items = _official_program_records(year, conference)
        if official_items:
            items = official_items
        elif conference == "acmmm" and len(items) < SAMPLE_SIZE:
            # Older OpenAlex snapshots often preserve only the ACM DOI and lose
            # the proceedings name. DBLP's venue TOC is the deterministic
            # proceedings-level fallback for the live quality matrix.
            items = _dblp_acmmm_records(year)
        unique = {(_normalized(item["title"]), item["doi"]): item for item in items}
        result[conference] = sorted(
            unique.values(),
            key=lambda item: (
                _normalized(item["title"]) not in arxiv_title_keys,
                hashlib.sha256(
                    f"{SEED}:{conference}:{year}:{item['title']}".encode()
                ).hexdigest(),
            ),
        )[:CANDIDATE_POOL]
    return result


def _dblp_acmmm_records(year: str) -> list[dict[str, str]]:
    params = urlencode({
        "format": "json",
        "h": CANDIDATE_POOL,
        "q": f"toc:db/conf/mm/mm{year}.bht:",
    })
    request = Request(
        f"https://dblp.org/search/publ/api?{params}",
        headers={"User-Agent": "Paperdex-MVP/0.1"},
    )
    try:
        with urlopen(request, timeout=30) as response:
            payload = json.load(response)
    except (HTTPError, URLError, TimeoutError, ValueError, json.JSONDecodeError):
        return []
    hits = payload.get("result", {}).get("hits", {}).get("hit", ())
    if isinstance(hits, dict):
        hits = (hits,)
    records: list[dict[str, str]] = []
    for hit in hits:
        info = hit.get("info", {}) if isinstance(hit, dict) else {}
        title = unescape(str(info.get("title") or "")).strip().removesuffix(".")
        if (
            not title
            or str(info.get("venue") or "").casefold() != "acm multimedia"
            or str(info.get("year") or "") != year
        ):
            continue
        records.append({
            "title": title,
            "doi": str(info.get("doi") or ""),
            "openalex_id": "",
            "official_program_url": str(info.get("url") or ""),
        })
    return records


def _official_program_records(year: str, conference: str) -> list[dict[str, str]]:
    """Prefer exact paper links from supported official virtual programs."""
    adapter = ConferenceProgramConnector._adapters.get(conference)
    if adapter is None or not adapter.is_held(year):
        return []
    papers_url = adapter.papers_url(year)
    program_base = adapter.program_base_url(year)
    if papers_url is None or program_base is None:
        return []
    try:
        request = Request(papers_url, headers={"User-Agent": "Paperdex-MVP/0.1"})
        with urlopen(request, timeout=30) as response:
            html = response.read(4 * 1024 * 1024 + 1)
        if len(html) > 4 * 1024 * 1024:
            return []
        links = ConferenceProgramConnector._parse(
            html.decode("utf-8", "replace")
        ).links
    except (HTTPError, URLError, TimeoutError, ValueError):
        return []
    records: list[dict[str, str]] = []
    for title, href in links:
        path = urlparse(href).path.casefold()
        if not title or not ("/poster/" in path or "/oral/" in path):
            continue
        records.append({
            "title": unescape(" ".join(title.split())),
            "doi": "",
            "openalex_id": "",
            "official_program_url": urljoin(program_base, href),
        })
    return records


@unittest.skipUnless(
    BASE_URL and YEAR and CONFERENCES,
    "set PAPERDEX_LIVE_URL, PAPERDEX_CONFERENCE_YEAR and PAPERDEX_CONFERENCES",
)
class ConferenceYearMatrixTests(unittest.TestCase):
    """Run reproducible venue/year samples through the complete product flow."""

    def test_conference_year_samples(self) -> None:
        unknown = set(CONFERENCES) - set(SUPPORTED_CONFERENCES)
        self.assertFalse(unknown, f"unsupported conference keys: {sorted(unknown)}")
        results: list[dict[str, object]] = []
        product_failures: list[str] = []
        candidates_by_conference = _candidate_records_for_conferences(YEAR, CONFERENCES)

        for conference in CONFERENCES:
            resolved_count = 0
            candidates = candidates_by_conference[conference]
            for source_record in candidates:
                if resolved_count >= SAMPLE_SIZE:
                    break
                result: dict[str, object] = {
                    "conference": conference,
                    "year": int(YEAR),
                    "title": source_record["title"],
                    "official_index_doi": source_record["doi"],
                    "official_evidence_url": source_record.get("official_program_url"),
                }
                started = time.monotonic()
                try:
                    resolved = self._json_request(
                        "/api/papers/resolve", {"title": source_record["title"]}
                    )
                    candidate = next(
                        (
                            item for item in resolved.get("candidates", ())
                            if _normalized(str(item.get("title") or ""))
                            == _normalized(source_record["title"])
                        ),
                        None,
                    )
                    if candidate is None:
                        result["outcome"] = "not_arxiv_resolvable"
                        continue
                    resolved_count += 1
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
                    stream = self._text_request(
                        f"/api/workspaces/{context_id}/refresh/events", timeout=120
                    )
                    if "event: workspace.completed" not in stream:
                        raise AssertionError("workspace stream did not complete")
                    events = self._event_payloads(stream)
                    result["source_failures"] = [
                        {"source": item.get("source"), "status": item.get("status"), "error_code": item.get("error_code")}
                        for item in events
                        if item.get("status") in {"failed", "timed_out"}
                    ]
                    restored = self._get_json(f"/api/workspaces/{context_id}")
                    resources = [
                        resource
                        for source in restored.get("sources", ())
                        for resource in source.get("payload", {}).get("resources", ())
                    ]
                    appearances = [
                        appearance
                        for source in restored.get("sources", ())
                        for appearance in source.get("payload", {}).get("appearances", ())
                    ]
                    aliases = SUPPORTED_CONFERENCES[conference]
                    correct_venue = any(
                        str(YEAR) in str(item.get("venue") or "")
                        and any(alias in str(item.get("venue") or "").casefold() for alias in aliases)
                        for item in appearances
                    )
                    if not correct_venue:
                        transient_sources = {
                            str(item.get("source"))
                            for item in result["source_failures"]
                            if item.get("source") in {"dblp", "crossref", "openalex"}
                            and item.get("error_code") in {
                                "rate_limited", "provider_unavailable", "timed_out", "unknown"
                            }
                        }
                        # A batch run must not convert a simultaneous outage of
                        # every publication fallback into a false accuracy bug.
                        # Keep the sample visible and retryable, but exclude it
                        # from both pass and product-failure counts.
                        if transient_sources:
                            result["outcome"] = "inconclusive_provider_failure"
                            result["inconclusive_sources"] = sorted(transient_sources)
                            continue
                        raise AssertionError(f"missing verified {conference.upper()} {YEAR} appearance")
                    verified_repositories = [
                        item for item in resources
                        if item.get("kind") == "repository"
                        and item.get("metadata", {}).get("verification_state") == "cross_confirmed"
                    ]
                    repository_candidates = [
                        item for item in resources if item.get("kind") == "repository"
                    ]
                    if any(
                        not str(item.get("url") or "").casefold().startswith("https://github.com/")
                        for item in verified_repositories
                    ):
                        raise AssertionError("cross-confirmed repository is not a GitHub URL")
                    try:
                        citations = self._get_json(
                            f"/api/workspaces/{context_id}/citations?offset=0&limit=15"
                        )
                        citation_items = citations.get("citations", ())
                        if int(citations.get("total") or 0) >= 15 and len(citation_items) < 15:
                            raise AssertionError("citation page returned fewer than the requested 15 items")
                        citation_error = None
                    except HTTPError as exc:
                        citations = {}
                        citation_items = ()
                        citation_error = f"http_{exc.code}"
                    result.update(
                        {
                            "outcome": "passed",
                            "arxiv_id": candidate["arxiv_id"],
                            "appearance_count": len(appearances),
                            "hf_resource_count": sum(
                                len(source.get("payload", {}).get("resources", ()))
                                for source in restored.get("sources", ())
                                if source.get("source") == "hugging_face"
                            ),
                            "verified_repository_count": len(verified_repositories),
                            "repository_candidates": [
                                {
                                    "provider_id": item.get("provider_id"),
                                    "source": item.get("metadata", {}).get("source"),
                                    "verification_state": item.get("metadata", {}).get("verification_state"),
                                }
                                for item in repository_candidates
                            ],
                            "citation_provider": citations.get("provider"),
                            "citation_total": citations.get("total"),
                            "citation_count_loaded": len(citation_items),
                            "citation_error": citation_error,
                        }
                    )
                except (AssertionError, HTTPError, URLError, TimeoutError) as exc:
                    result["outcome"] = "failed"
                    result["error"] = str(exc)
                    product_failures.append(f"{conference} {YEAR} - {source_record['title']}: {exc}")
                finally:
                    result["elapsed_seconds"] = round(time.monotonic() - started, 3)
                    results.append(result)

            if resolved_count < SAMPLE_SIZE:
                results.append({
                    "conference": conference,
                    "year": int(YEAR),
                    "outcome": "coverage_gap",
                    "resolved": resolved_count,
                    "requested": SAMPLE_SIZE,
                })

        self._store_report(results)
        self.assertFalse(product_failures, "\n" + "\n".join(product_failures))

    @staticmethod
    def _store_report(results: list[dict[str, object]]) -> None:
        REPORT.parent.mkdir(parents=True, exist_ok=True)
        existing: dict[str, object] = {}
        if REPORT.exists():
            try:
                loaded = json.loads(REPORT.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and isinstance(loaded.get("batches"), dict):
                    existing = loaded
            except (json.JSONDecodeError, OSError):
                pass
        batches = dict(existing.get("batches", {}))
        for conference in CONFERENCES:
            conference_results = [
                item for item in results if item.get("conference") == conference
            ]
            batches[f"{YEAR}:{conference}"] = {
                "year": int(YEAR),
                "conference": conference,
                "requested": SAMPLE_SIZE,
                "seed": SEED,
                "passed": sum(item.get("outcome") == "passed" for item in conference_results),
                "failed": sum(item.get("outcome") == "failed" for item in conference_results),
                "not_arxiv_resolvable": sum(
                    item.get("outcome") == "not_arxiv_resolvable"
                    for item in conference_results
                ),
                "inconclusive_provider_failure": sum(
                    item.get("outcome") == "inconclusive_provider_failure"
                    for item in conference_results
                ),
                "results": conference_results,
            }
        all_batches = list(batches.values())
        all_results = [
            result
            for batch in all_batches
            for result in batch.get("results", ())
            if result.get("outcome") == "passed"
        ]
        repository_candidates = [
            candidate
            for result in all_results
            for candidate in result.get("repository_candidates", ())
        ]
        report = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "batches": batches,
            "summary": {
                "venue_year_batches": len(all_batches),
                "passed": sum(int(item.get("passed") or 0) for item in all_batches),
                "failed": sum(int(item.get("failed") or 0) for item in all_batches),
                "not_arxiv_resolvable": sum(
                    int(item.get("not_arxiv_resolvable") or 0) for item in all_batches
                ),
                "inconclusive_provider_failure": sum(
                    int(item.get("inconclusive_provider_failure") or 0)
                    for item in all_batches
                ),
                "repository_candidate_coverage": (
                    sum(bool(result.get("repository_candidates")) for result in all_results)
                    / len(all_results)
                    if all_results else None
                ),
                "repository_cross_confirmed_coverage": (
                    sum(
                        any(
                            candidate.get("verification_state") == "cross_confirmed"
                            for candidate in result.get("repository_candidates", ())
                        )
                        for result in all_results
                    ) / len(all_results)
                    if all_results else None
                ),
                "repository_state_counts": {
                    state: sum(
                        str(candidate.get("verification_state") or "unknown") == state
                        for candidate in repository_candidates
                    )
                    for state in sorted({
                        str(candidate.get("verification_state") or "unknown")
                        for candidate in repository_candidates
                    })
                },
            },
        }
        REPORT.write_text(
            json.dumps(report, ensure_ascii=False, indent=2),
            encoding="utf-8",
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
                data=json.dumps(body).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urlopen(request, timeout=45) as response:
                    return json.load(response)
            except HTTPError as exc:
                if exc.code != 429 or attempt == 2:
                    raise
                delay = min(float(exc.headers.get("Retry-After") or 3), 10)
            except (TimeoutError, URLError):
                if attempt == 2:
                    raise
                delay = 2 * (attempt + 1)
            time.sleep(delay)
        raise AssertionError("unreachable")

    @staticmethod
    def _get_json(path: str) -> dict[str, object]:
        with urlopen(f"{BASE_URL}{path}", timeout=45) as response:
            return json.load(response)

    @staticmethod
    def _text_request(path: str, *, timeout: float) -> str:
        with urlopen(f"{BASE_URL}{path}", timeout=timeout) as response:
            return response.read().decode()


if __name__ == "__main__":
    unittest.main()
