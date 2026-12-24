"""Exercise actual paper resolution, scholarly providers and Gemini end to end."""
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from fastapi.testclient import TestClient

from apps.api.app import create_app
from packages.storage import SQLiteWorkspaceRepository


def main():
    with TemporaryDirectory() as scratch:
        repository = SQLiteWorkspaceRepository(Path(scratch) / "check.sqlite3")
        try:
            with TestClient(create_app(repository=repository)) as client:
                for query in ("agenticroborl", "Attention Is All You Need"):
                    resolved = client.post("/api/papers/resolve", json={"title": query})
                    print(json.dumps({"query": query, "resolve": resolved.status_code}), flush=True)
                    candidates = resolved.json().get("candidates", [])
                    if not candidates:
                        continue
                    paper = candidates[0]
                    created = client.post("/api/workspaces", json={
                        "title": paper["title"], "arxiv_id": paper["arxiv_id"],
                        "metadata": {"abstract": paper["abstract"]},
                    })
                    if created.status_code != 201:
                        print("Workspace failed", created.status_code, flush=True)
                        continue
                    context = created.json()["paper"]["context_id"]
                    for kind in ("related", "citations"):
                        started = perf_counter()
                        result = client.post(f"/api/workspaces/{context}/gemini", params={"kind": kind})
                        data = result.json()
                        print(json.dumps({
                            "query": query, "kind": kind, "status": result.status_code,
                            "seconds": round(perf_counter() - started, 2),
                            "candidate_count": data.get("candidate_count"),
                            "items": [item["title"] for item in data.get("items", [])],
                            "detail": data.get("detail"),
                        }), flush=True)
        finally:
            asyncio.run(repository.close())


if __name__ == "__main__":
    main()
