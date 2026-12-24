"""Serve indexed recommendations immediately and refine them in the background."""
import asyncio
from collections import Counter
from datetime import timedelta
import hashlib
import json
import math
import re

import httpx

from packages.connectors.gemini_ranking import rank_papers
from packages.domain import utc_now


def lexical_recommendations(title, abstract, candidates):
    def words(text):
        return [word for word in re.findall(r"[a-z0-9]+", str(text).lower())
                if len(word) > 2 and word not in {
                    "the", "and", "for", "with", "from", "that", "this", "are",
                    "paper", "our", "using", "propose", "method", "model",
                }]

    documents = [
        Counter(words(item.get("title", "")) * 3 + words(item.get("abstract", "")))
        for item in candidates
    ]
    seed = Counter(words(title) * 3 + words(abstract))
    frequency = Counter(word for document in documents for word in document)

    def vector(document):
        return {word: (1 + math.log(count)) * (1 + math.log(
            (1 + len(documents)) / (1 + frequency[word])
        )) for word, count in document.items()}

    query = vector(seed)
    query_norm = math.sqrt(sum(value * value for value in query.values())) or 1

    def score(index):
        document = vector(documents[index])
        norm = math.sqrt(sum(value * value for value in document.values())) or 1
        similarity = sum(value * query.get(word, 0) for word, value in document.items()) / (norm * query_norm)
        return similarity, -index

    return [candidates[index] for index in sorted(range(len(candidates)), key=score, reverse=True)[:5]]


class RecommendationCoordinator:
    def __init__(self, repository):
        self.repository = repository
        self.tasks = {}
        self.responses = {}

    async def select(self, settings, title, abstract, candidates, kind):
        payload = {"title": title, "abstract": abstract, "candidates": candidates,
                   "model": settings.gemini_model, "kind": kind}
        key = hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()
        cached = await self.repository.get_response_cache("gemini_background_v2", key)
        if cached is not None and not cached.is_expired():
            return {**cached.data, "from_cache": True}
        if key in self.tasks:
            return self.responses[key]
        base = {
            "items": lexical_recommendations(title, abstract, candidates),
            "kind": kind, "candidate_count": len(candidates), "provider": "lexical",
            "status": "pending", "model": settings.gemini_model, "from_cache": False,
        }
        if len(self.tasks) >= 4:
            return {**base, "status": "fallback", "message": "Gemini is busy. Indexed recommendations are shown."}
        self.responses[key] = base
        self.tasks[key] = asyncio.create_task(
            self._refine(key, settings, title, abstract, candidates, base)
        )
        return base

    async def _refine(self, key, settings, title, abstract, candidates, base):
        try:
            async with asyncio.timeout(45):
                items = await rank_papers(settings, title, abstract, candidates)
            response = {**base, "items": items, "provider": "gemini", "status": "ready"}
        except (httpx.HTTPError, TimeoutError, ValueError, KeyError, IndexError, TypeError) as exc:
            message = "Gemini is temporarily unavailable. Indexed recommendations are shown."
            if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
                message = "Gemini response was delayed. Indexed recommendations are shown."
            elif isinstance(exc, httpx.HTTPStatusError):
                status = exc.response.status_code
                if status in (400, 401, 403):
                    message = "Check the Gemini API key and model access. Indexed recommendations are shown."
                elif status == 429:
                    message = "Gemini quota reached. Indexed recommendations are shown."
                elif status == 404:
                    message = "The configured Gemini model is unavailable. Indexed recommendations are shown."
            response = {**base, "status": "fallback", "message": message}
        try:
            await self.repository.put_response_cache(
                "gemini_background_v2", key, response,
                utc_now() + (timedelta(hours=6) if response["status"] == "ready" else timedelta(minutes=1)),
            )
        finally:
            self.tasks.pop(key, None)
            self.responses.pop(key, None)

    async def close(self):
        tasks = tuple(self.tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.tasks.clear()
        self.responses.clear()
