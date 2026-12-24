from __future__ import annotations

import json
import unittest
from pathlib import Path

import httpx

from packages.connectors import HuggingFacePapersConnector
from packages.domain import ArtifactKind, PaperIdentity


FIXTURE = (
    Path(__file__).parent
    / "fixtures"
    / "hugging_face"
    / "paper_artifact_cases.json"
)


class HuggingFacePapersConnectorTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        cases = json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.cases = {case["id"]: case for case in cases}

        def handler(request: httpx.Request) -> httpx.Response:
            paper_id = request.url.path.rsplit("/", 1)[-1]
            if paper_id not in self.cases:
                return httpx.Response(404, request=request)
            return httpx.Response(200, json=self.cases[paper_id], request=request)

        self.client = httpx.AsyncClient(
            base_url="https://huggingface.co",
            transport=httpx.MockTransport(handler),
        )
        self.connector = HuggingFacePapersConnector(client=self.client)

    async def asyncTearDown(self) -> None:
        await self.client.aclose()

    async def test_maps_only_title_relevant_artifacts_and_keeps_provider_totals(self) -> None:
        payload = await self.connector.fetch(self.paper("2504.20438"))
        resources = payload.data["resources"]

        self.assertEqual(
            [item.kind for item in resources],
            [
                ArtifactKind.REPOSITORY,
                ArtifactKind.PROJECT_PAGE,
                ArtifactKind.MODEL,
            ],
        )
        self.assertEqual(resources[0].provider_id, "hustvl/PixelHacker")
        self.assertEqual(resources[0].metadata["stars"], 582)
        self.assertEqual(resources[1].url, "https://hustvl.github.io/PixelHacker")
        self.assertEqual(resources[2].provider_id, "hustvl/PixelHacker")
        self.assertEqual(payload.data["counts"]["spaces"], 1)
        self.assertEqual(payload.data["shown_counts"]["spaces"], 0)
        self.assertEqual(resources[2].metadata["relationship"], "cites_paper")

    async def test_maps_datasets(self) -> None:
        payload = await self.connector.fetch(self.paper("2602.20951"))
        resource = next(
            item for item in payload.data["resources"] if item.kind is ArtifactKind.DATASET
        )

        self.assertEqual(resource.kind, ArtifactKind.DATASET)
        self.assertEqual(resource.provider_id, "KRAFTON/ArtiBench")
        self.assertEqual(payload.data["counts"]["datasets"], 1)

    async def test_ignores_invalid_repository_and_project_urls(self) -> None:
        self.cases["2504.20438"]["githubRepo"] = "https://example.com/not-github"
        self.cases["2504.20438"]["projectPage"] = "javascript:alert(1)"

        payload = await self.connector.fetch(self.paper("2504.20438"))
        kinds = {item.kind for item in payload.data["resources"]}

        self.assertNotIn(ArtifactKind.REPOSITORY, kinds)
        self.assertNotIn(ArtifactKind.PROJECT_PAGE, kinds)

    async def test_ignores_private_spaces(self) -> None:
        self.cases["2504.20438"]["linkedSpaces"].append(
            {"id": "private/Research-Demo", "private": True, "running": True}
        )

        payload = await self.connector.fetch(self.paper("2504.20438"))
        provider_ids = {item.provider_id for item in payload.data["resources"]}

        self.assertNotIn("private/Research-Demo", provider_ids)

    async def test_ignores_spaces_that_are_not_running(self) -> None:
        self.cases["2504.20438"]["linkedSpaces"].append(
            {"id": "broken/Research-Demo", "private": False, "running": False}
        )

        payload = await self.connector.fetch(self.paper("2504.20438"))
        provider_ids = {item.provider_id for item in payload.data["resources"]}

        self.assertNotIn("broken/Research-Demo", provider_ids)
        self.assertEqual(payload.data["counts"]["spaces"], 1)

    async def test_running_space_must_also_match_the_paper_title(self) -> None:
        self.cases["2504.20438"]["linkedSpaces"].append(
            {"id": "hustvl/PixelHacker-Demo", "private": False, "running": True}
        )

        payload = await self.connector.fetch(self.paper("2504.20438"))
        provider_ids = {item.provider_id for item in payload.data["resources"]}

        self.assertIn("hustvl/PixelHacker-Demo", provider_ids)
        self.assertNotIn("multimodalart/Moebius", provider_ids)

    async def test_auto_added_repository_is_explicitly_unverified(self) -> None:
        self.cases["2504.20438"]["githubRepoAddedBy"] = "auto"

        payload = await self.connector.fetch(self.paper("2504.20438"))
        repository = next(
            item for item in payload.data["resources"]
            if item.kind is ArtifactKind.REPOSITORY
        )

        self.assertEqual(repository.metadata["confidence"], "low")
        self.assertEqual(repository.metadata["verification_state"], "unverified")

    async def test_quality_regression_hides_wrong_llava_auto_repo_from_verified_state(self) -> None:
        self.cases["2408.03326"] = {
            "id": "2408.03326",
            "githubRepo": "https://github.com/MindSpore-scientific-2/code-14",
            "githubRepoAddedBy": "auto",
            "linkedModels": [{"id": "lmms-lab/llava-onevision-qwen2-7b-ov", "private": False}],
            "linkedDatasets": [],
            "linkedSpaces": [],
            "numTotalModels": 36,
            "numTotalDatasets": 3,
            "numTotalSpaces": 31,
        }

        payload = await self.connector.fetch(
            PaperIdentity("paper_llava", "LLaVA-OneVision: Easy Visual Task Transfer", "2408.03326")
        )
        repository = next(
            item for item in payload.data["resources"]
            if item.kind is ArtifactKind.REPOSITORY
        )

        self.assertEqual(repository.provider_id, "MindSpore-scientific-2/code-14")
        self.assertNotEqual(repository.metadata["verification_state"], "cross_confirmed")
        self.assertLessEqual(payload.data["shown_counts"]["models"], 3)

    async def test_quality_regression_ranks_gemma_models_without_claiming_officiality(self) -> None:
        self.cases["2607.02770"] = {
            "id": "2607.02770",
            "githubRepo": None,
            "linkedModels": [
                {"id": "community/unrelated-model", "private": False, "downloads": 999999},
                {"id": "google/gemma-4-E4B", "private": False, "downloads": 10},
            ],
            "linkedDatasets": [],
            "linkedSpaces": [],
            "numTotalModels": 79,
            "numTotalDatasets": 0,
            "numTotalSpaces": 1026,
        }

        payload = await self.connector.fetch(
            PaperIdentity("paper_gemma", "Gemma 4 Technical Report", "2607.02770")
        )
        models = [
            item for item in payload.data["resources"]
            if item.kind is ArtifactKind.MODEL
        ]

        self.assertEqual(
            [item.provider_id for item in models],
            ["google/gemma-4-E4B", "community/unrelated-model"],
        )
        self.assertEqual(models[0].metadata["verification_state"], "community_artifact")
        self.assertEqual(payload.data["counts"]["spaces"], 1026)

    async def test_keeps_paper_linked_branded_model_and_dataset_when_title_differs(self) -> None:
        self.cases["2512.02787"] = {
            "id": "2512.02787",
            "title": "Diagnose, Correct, and Learn from Manipulation Failures via Visual Symbols",
            "linkedModels": [
                {
                    "id": "sii-rhos-ai/ViFailback-8B",
                    "private": False,
                    "downloads": 69,
                }
            ],
            "linkedDatasets": [
                {
                    "id": "sii-rhos-ai/ViFailback-Dataset",
                    "private": False,
                    "downloads": 4639,
                }
            ],
            "linkedSpaces": [],
            "numTotalModels": 1,
            "numTotalDatasets": 1,
            "numTotalSpaces": 0,
        }

        payload = await self.connector.fetch(self.paper("2512.02787"))
        linked = {
            item.provider_id: item
            for item in payload.data["resources"]
            if item.kind in {ArtifactKind.MODEL, ArtifactKind.DATASET}
        }

        self.assertEqual(
            set(linked),
            {
                "sii-rhos-ai/ViFailback-8B",
                "sii-rhos-ai/ViFailback-Dataset",
            },
        )
        self.assertTrue(all(item.metadata["relevance_score"] == 0 for item in linked.values()))
        self.assertTrue(
            all(item.metadata["verification_state"] == "community_artifact" for item in linked.values())
        )
        self.assertEqual(payload.data["shown_counts"], {"models": 1, "datasets": 1, "spaces": 0})

    async def test_missing_paper_is_an_empty_result(self) -> None:
        payload = await self.connector.fetch(self.paper("0000.00000"))

        self.assertTrue(payload.is_empty)

    async def test_keeps_index_only_paper_record_separate_from_artifacts(self) -> None:
        self.cases["2510.01642"] = {
            "id": "2510.01642",
            "title": "FailSafe: Reasoning and Recovery from Failures in Vision-Language-Action Models",
            "githubRepo": None,
            "projectPage": None,
            "linkedModels": [],
            "linkedDatasets": [],
            "linkedSpaces": [],
            "numTotalModels": 0,
            "numTotalDatasets": 0,
            "numTotalSpaces": 0,
        }

        payload = await self.connector.fetch(self.paper("2510.01642"))

        self.assertFalse(payload.is_empty)
        self.assertEqual(payload.data["resources"], ())
        self.assertEqual(
            payload.data["paper_record"]["url"],
            "https://huggingface.co/papers/2510.01642",
        )

    def paper(self, arxiv_id: str) -> PaperIdentity:
        return PaperIdentity(
            context_id=f"paper_{arxiv_id.replace('.', '_')}",
            title=self.cases.get(arxiv_id, {}).get("title", "Fixture paper"),
            arxiv_id=arxiv_id,
        )


if __name__ == "__main__":
    unittest.main()
