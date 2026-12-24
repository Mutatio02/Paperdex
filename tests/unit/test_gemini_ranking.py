import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from packages.connectors.gemini_ranking import rank_papers


class GeminiRankingTests(unittest.IsolatedAsyncioTestCase):
    async def test_retries_transient_provider_overload(self):
        factory = httpx.AsyncClient
        calls = []

        def handler(request):
            calls.append(request)
            if len(calls) == 1:
                return httpx.Response(503, json={"error": {"status": "UNAVAILABLE"}})
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [
                {"text": '{"ids":[0]}'}
            ]}}]})

        settings = SimpleNamespace(gemini_model="gemini-3-flash-preview", gemini_api_key="test")
        candidates = [{"title": "Verified record"}]
        with patch("packages.connectors.gemini_ranking.httpx.AsyncClient",
                   side_effect=lambda **kwargs: factory(transport=httpx.MockTransport(handler), **kwargs)):
            result = await rank_papers(settings, "Seed", "", candidates)
        self.assertEqual(result, candidates)
        self.assertEqual(len(calls), 2)

    async def test_rejects_invented_ids_and_preserves_actual_records(self):
        factory = httpx.AsyncClient

        def handler(request):
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [
                {"text": '{"ids":[999,1,1,-1,true,0]}'}
            ]}}]})

        candidates = [{"title": "Real paper A"}, {"title": "Real paper B"}]
        settings = SimpleNamespace(gemini_model="gemini-2.5-flash", gemini_api_key="test")
        with patch("packages.connectors.gemini_ranking.httpx.AsyncClient",
                   side_effect=lambda **kwargs: factory(transport=httpx.MockTransport(handler), **kwargs)):
            result = await rank_papers(settings, "Seed", "", candidates)
        self.assertEqual(result, [candidates[1], candidates[0]])
