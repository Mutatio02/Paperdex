"""Measure live Paperdex search with a disposable database."""
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
import json

from fastapi.testclient import TestClient

from apps.api.app import create_app
from packages.storage import SQLiteWorkspaceRepository


def measure(client, query, target):
    start = perf_counter()
    response = client.post("/api/papers/resolve", json={"title": query})
    payload = response.json()
    candidates = payload.get("candidates", [])
    ranks = [index for index, item in enumerate(candidates, 1) if item.get("arxiv_id") == target]
    return {
        "query": query,
        "http": response.status_code,
        "seconds": round(perf_counter() - start, 2),
        "rank": ranks[0] if ranks else None,
        "mode": payload.get("search_mode"),
        "top5": [[item.get("arxiv_id"), item["title"]] for item in candidates[:5]],
        "error": payload.get("detail"),
    }


def main():
    cases = (
        ("harness", "2607.08448"),
        ("agenticroborl", "2610.28589"),
        ("enpire", "2606.19980"),
        ("harness vla", "2607.08448"),
        ("https://arxiv.org/abs/2607.08448", "2607.08448"),
        ("robot policy self-improvement", "2606.19980"),
    )
    with TemporaryDirectory() as scratch:
        repository = SQLiteWorkspaceRepository(Path(scratch) / "search.sqlite3")
        try:
            with TestClient(create_app(repository=repository)) as client:
                for query, target in cases:
                    print(json.dumps(measure(client, query, target), ensure_ascii=True), flush=True)
        finally:
            asyncio.run(repository.close())


if __name__ == "__main__":
    main()
