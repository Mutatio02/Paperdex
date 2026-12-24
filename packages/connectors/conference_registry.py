from __future__ import annotations

from dataclasses import asdict, dataclass
import re


@dataclass(frozen=True, slots=True)
class ConferenceSupport:
    key: str
    name: str
    domains: tuple[str, ...]
    official_homepage: str = ""
    openreview_years: tuple[int, ...] = ()
    proceedings_provider: str | None = None
    proceedings_years: tuple[int, ...] = ()
    program_years: tuple[int, ...] = ()
    status: str = "metadata"
    notes: str = ""

    def as_public_dict(self) -> dict[str, object]:
        return asdict(self)


def _years(start: int, end: int) -> tuple[int, ...]:
    return tuple(range(start, end + 1))


# This registry is the product's support contract, not a list of every venue a
# generic index might happen to return. Years are added only after an official
# source path and representative papers have been checked.
CONFERENCE_SUPPORT: tuple[ConferenceSupport, ...] = (
    ConferenceSupport("3dv", "3DV", ("vision", "3d_vision"), official_homepage="https://3dvconf.github.io/", proceedings_provider="IEEE/DBLP", proceedings_years=_years(2017, 2026), status="proceedings"),
    ConferenceSupport("cvpr", "CVPR", ("vision",), official_homepage="https://openaccess.thecvf.com/", proceedings_provider="CVF Open Access", proceedings_years=_years(2017, 2026), program_years=_years(2023, 2026), status="program"),
    ConferenceSupport("iccv", "ICCV", ("vision",), official_homepage="https://openaccess.thecvf.com/", proceedings_provider="CVF Open Access", proceedings_years=(2017, 2019, 2021, 2023, 2025), program_years=(2025,), status="program"),
    ConferenceSupport("eccv", "ECCV", ("vision",), official_homepage="https://www.ecva.net/", proceedings_provider="ECVA/Springer", proceedings_years=(2018, 2020, 2022, 2024), program_years=(2024,), status="program"),
    ConferenceSupport("wacv", "WACV", ("vision",), official_homepage="https://openaccess.thecvf.com/", proceedings_provider="CVF Open Access", proceedings_years=_years(2017, 2026), program_years=(2026,), status="program"),
    ConferenceSupport("neurips", "NeurIPS", ("machine_learning",), official_homepage="https://proceedings.neurips.cc/", openreview_years=_years(2021, 2026), proceedings_provider="NeurIPS Proceedings", proceedings_years=_years(2017, 2025), program_years=_years(2017, 2026), status="program"),
    ConferenceSupport("icml", "ICML", ("machine_learning",), official_homepage="https://proceedings.mlr.press/", openreview_years=_years(2023, 2026), proceedings_provider="PMLR", proceedings_years=_years(2017, 2025), program_years=_years(2017, 2026), status="program"),
    ConferenceSupport("iclr", "ICLR", ("machine_learning",), official_homepage="https://openreview.net/group?id=ICLR.cc", openreview_years=_years(2018, 2026), proceedings_provider="OpenReview", proceedings_years=_years(2018, 2026), program_years=_years(2018, 2026), status="program"),
    ConferenceSupport("acl", "ACL", ("nlp",), official_homepage="https://aclanthology.org/venues/acl/", proceedings_provider="ACL Anthology", proceedings_years=_years(2017, 2026), status="proceedings"),
    ConferenceSupport("emnlp", "EMNLP", ("nlp",), official_homepage="https://aclanthology.org/venues/emnlp/", proceedings_provider="ACL Anthology", proceedings_years=_years(2017, 2025), status="proceedings"),
    ConferenceSupport("naacl", "NAACL", ("nlp",), official_homepage="https://aclanthology.org/venues/naacl/", proceedings_provider="ACL Anthology", proceedings_years=_years(2018, 2025), status="proceedings"),
    ConferenceSupport("icra", "ICRA", ("robotics",), official_homepage="https://www.ieee-ras.org/conferences-workshops/fully-sponsored/icra", proceedings_provider="IEEE/DBLP", proceedings_years=_years(2017, 2025), status="metadata"),
    ConferenceSupport("aaai", "AAAI", ("artificial_intelligence",), official_homepage="https://aaai.org/conference/aaai/", proceedings_provider="AAAI OJS/Crossref", proceedings_years=_years(2017, 2026), status="proceedings", notes="Venue and publication only; track and presentation require separate official evidence."),
    ConferenceSupport("colm", "COLM", ("language_models",), official_homepage="https://colmweb.org/", openreview_years=(2024, 2025, 2026), proceedings_provider="OpenReview", proceedings_years=(2024, 2025), status="openreview"),
)


# Discovery catalogs are useful for auditing venue coverage and search UX, but
# are never treated as publication evidence. Paper-level verification still
# comes from the official homepage/program/proceedings recorded above.
CONFERENCE_REFERENCE_CATALOGS: tuple[dict[str, object], ...] = (
    {
        "name": "PaperList",
        "url": "https://paperlist.ai/en/conferences",
        "role": "discovery_ux_benchmark",
        "authoritative": False,
    },
    {
        "name": "AI Conferences Info",
        "url": "https://github.com/george-gca/ai_conferences_info",
        "role": "coverage_registry_cross_check",
        "authoritative": False,
    },
)


CONFERENCE_BY_KEY = {item.key: item for item in CONFERENCE_SUPPORT}


# Historical OpenReview records still need stable display names even when a
# venue is outside the product's actively queried conference set.
_OPENREVIEW_DISPLAY_ALIASES: tuple[tuple[str, str], ...] = (
    ("mlsys.org", "MLSys"),
    ("acmmm.org", "ACM Multimedia"),
)


def public_conference_support() -> tuple[dict[str, object], ...]:
    return tuple(item.as_public_dict() for item in CONFERENCE_SUPPORT)


_VENUE_MARKERS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("3dv", ("3dv", "international conference on 3d vision")),
    ("cvpr", ("cvpr", "computer vision and pattern recognition")),
    ("iccv", ("iccv", "international conference on computer vision")),
    ("eccv", ("eccv", "european conference on computer vision")),
    ("wacv", ("wacv", "winter conference on applications of computer vision")),
    ("neurips", ("neurips", "nips", "neural information processing systems")),
    ("colm", ("colm", "conference on language modeling")),
    ("iclr", ("iclr", "learning representations")),
    ("icml", ("icml", "international conference on machine learning")),
    ("aaai", ("aaai",)),
    ("acl", ("acl", "association for computational linguistics")),
    ("emnlp", ("emnlp", "empirical methods in natural language processing")),
    ("naacl", ("naacl", "north american chapter of the association for computational linguistics")),
    ("icra", ("icra", "international conference on robotics and automation")),
)


def conference_key_from_evidence(venue: str, venue_id: str = "") -> str | None:
    evidence = f"{venue} {venue_id}".casefold()
    return next(
        (
            key
            for key, markers in _VENUE_MARKERS
            if any(re.search(rf"(?<![a-z0-9]){re.escape(marker)}(?![a-z0-9])", evidence) for marker in markers)
        ),
        None,
    )


def canonical_openreview_venue(venue: str, venue_id: str) -> str:
    """Normalize known main-conference names without flattening workshops."""

    if "workshop" in f"{venue} {venue_id}".casefold():
        return venue
    key = conference_key_from_evidence(venue, venue_id)
    year = re.search(r"\b(20\d{2})\b", f"{venue_id} {venue}")
    support = CONFERENCE_BY_KEY.get(key or "")
    if support and year:
        return f"{support.name} {year.group(1)}"
    evidence = f"{venue_id} {venue}".casefold()
    alias = next(
        (name for marker, name in _OPENREVIEW_DISPLAY_ALIASES if marker in evidence),
        None,
    )
    return f"{alias} {year.group(1)}" if alias and year else venue
