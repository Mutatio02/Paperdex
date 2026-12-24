from __future__ import annotations

import re


SUPPORTED_JOURNALS: tuple[dict[str, object], ...] = (
    {
        "key": "tmlr",
        "name": "TMLR",
        "full_name": "Transactions on Machine Learning Research",
        "markers": ("tmlr", "transactions on machine learning research"),
        "submission_model": "rolling",
        "submission_status": "Rolling submissions",
        "deadline_label": "No fixed deadline",
        "submission_url": "https://openreview.net/group?id=TMLR",
        "policy_url": "https://jmlr.org/tmlr/submissions.html",
    },
    {
        "key": "tpami",
        "name": "TPAMI",
        "full_name": "IEEE Transactions on Pattern Analysis and Machine Intelligence",
        "markers": (
            "tpami",
            "ieee transactions on pattern analysis and machine intelligence",
            "ieee trans pattern anal mach intell",
            "transactions on pattern analysis and machine intelligence",
        ),
        "submission_model": "rolling",
        "submission_status": "Regular submissions open",
        "deadline_label": "No fixed deadline",
        "submission_url": "https://mc.manuscriptcentral.com/tpami-cs",
        "policy_url": "https://www.computer.org/digital-library/journals/tp/cfp-ieee-pattern-analysis-machine-intelligence",
    },
)


def journal_key_from_evidence(*values: object) -> str | None:
    evidence = " ".join(str(value or "") for value in values).casefold()
    normalized = " ".join(re.findall(r"[a-z0-9]+", evidence))
    for journal in SUPPORTED_JOURNALS:
        for marker in journal["markers"]:
            marker_key = " ".join(re.findall(r"[a-z0-9]+", str(marker).casefold()))
            if re.search(rf"(?<![a-z0-9]){re.escape(marker_key)}(?![a-z0-9])", normalized):
                return str(journal["key"])
    return None


def journal_name(key: str) -> str:
    return next(
        (str(item["name"]) for item in SUPPORTED_JOURNALS if item["key"] == key),
        key.upper(),
    )


def public_journal_support() -> tuple[dict[str, str], ...]:
    return tuple(
        {
            "key": str(item["key"]),
            "name": str(item["name"]),
            "full_name": str(item["full_name"]),
            "submission_model": str(item["submission_model"]),
            "submission_status": str(item["submission_status"]),
            "deadline_label": str(item["deadline_label"]),
            "submission_url": str(item["submission_url"]),
            "policy_url": str(item["policy_url"]),
        }
        for item in SUPPORTED_JOURNALS
    )
