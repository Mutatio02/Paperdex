import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx

from packages.orchestration.recommendations import RecommendationCoordinator, lexical_recommendations
from packages.storage import SQLiteWorkspaceRepository


class RecommendationsTests(unittest.IsolatedAsyncioTestCase):
    async def test_pending_is_immediate_and_duplicate_calls_share_one_refinement(self):
        with TemporaryDirectory() as folder:
            repository = SQLiteWorkspaceRepository(Path(folder) / "check.sqlite3")
            coordinator = RecommendationCoordinator(repository)
            gate = asyncio.Event()
            calls = []
            candidates = [{"title": "Meta Harness", "year": 2026}, {"title": "Unrelated"}]

            async def refine(*args):
                calls.append(args)
                await gate.wait()
                return [candidates[0]]

            settings = SimpleNamespace(gemini_model="fixture")
            try:
                with patch("packages.orchestration.recommendations.rank_papers", side_effect=refine):
                    first = await coordinator.select(settings, "Meta Harness", "", candidates, "related")
                    second = await coordinator.select(settings, "Meta Harness", "", candidates, "related")
                    self.assertEqual(first["status"], "pending")
                    self.assertEqual(first["items"][0]["title"], "Meta Harness")
                    self.assertEqual(first, second)
                    await asyncio.sleep(0)
                    self.assertEqual(len(calls), 1)
                    tasks = tuple(coordinator.tasks.values())
                    gate.set()
                    await asyncio.gather(*tasks)
                    ready = await coordinator.select(settings, "Meta Harness", "", candidates, "related")
                    self.assertEqual(ready["provider"], "gemini")
                    self.assertTrue(ready["from_cache"])
            finally:
                await coordinator.close()
                await repository.close()

    async def test_provider_failure_retains_usable_results_and_cools_down(self):
        with TemporaryDirectory() as folder:
            repository = SQLiteWorkspaceRepository(Path(folder) / "check.sqlite3")
            coordinator = RecommendationCoordinator(repository)
            settings = SimpleNamespace(gemini_model="fixture")
            candidates = [{"title": "Verified paper", "year": 2026}]
            try:
                with patch("packages.orchestration.recommendations.rank_papers", side_effect=httpx.ReadTimeout("timeout")) as rank:
                    await coordinator.select(settings, "Seed", "", candidates, "citations")
                    await asyncio.gather(*tuple(coordinator.tasks.values()))
                    result = await coordinator.select(settings, "Seed", "", candidates, "citations")
                    self.assertEqual(result["status"], "fallback")
                    self.assertEqual(result["items"], candidates)
                    self.assertEqual(result["provider"], "lexical")
                    rank.assert_awaited_once()
            finally:
                await coordinator.close()
                await repository.close()
