from __future__ import annotations

import asyncio
import unittest

import httpx

from packages.connectors import ConnectorRequestError, PapersWithCodeConnector
from packages.domain import ArtifactKind, PaperIdentity, SourceErrorCode


class PapersWithCodeConnectorTests(unittest.IsolatedAsyncioTestCase):
    async def test_acl_anthology_url_restores_findings_parent_venue(self) -> None:
        body = {
            "id": "3042",
            "arxiv_id": "2001.11128",
            "proceeding": "Findings of the Association for Computational Linguistics 2020",
            "conference_url_abs": "https://aclanthology.org/2020.findings-emnlp.106",
            "repositories": [],
            "project_pages": [],
            "hf_models": [],
            "hf_datasets": [],
            "hf_spaces": [],
        }
        async with self.client(body) as client:
            result = await PapersWithCodeConnector(client=client).fetch(
                self.paper("Learning Robust and Multilingual Speech Representations", "2001.11128")
            )

        appearance = result.data["appearances"][0]
        self.assertEqual(appearance.venue, "Findings of EMNLP 2020")
        self.assertEqual(appearance.conference_year, 2020)
        self.assertEqual(appearance.track, "Findings")
        self.assertEqual(
            appearance.field_evidence["venue"][0]["verification_state"],
            "index_linked",
        )

    async def test_maps_only_official_candidates_and_cleans_proceeding(self) -> None:
        body = {
            "id": "755",
            "arxiv_id": "1706.03762",
            "proceeding": "NeurIPS 2017 12",
            "conference_slug": "neurips-2017",
            "repositories": [
                {
                    "id": "119192",
                    "url": "https://github.com/tensorflow/tensor2tensor",
                    "num_stars": 17457,
                    "is_official": True,
                },
                {
                    "id": "unofficial",
                    "url": "https://github.com/YUHANYU/Reproduce_Transformer",
                    "is_official": False,
                },
            ],
            "project_pages": [],
            "hf_models": [],
            "hf_datasets": [],
            "hf_spaces": [],
        }
        async with self.client(body) as client:
            result = await PapersWithCodeConnector(client=client).fetch(
                self.paper("Attention Is All You Need", "1706.03762")
            )

        repositories = [
            item for item in result.data["resources"]
            if item.kind is ArtifactKind.REPOSITORY
        ]
        self.assertEqual([item.provider_id for item in repositories], ["tensorflow/tensor2tensor"])
        self.assertEqual(repositories[0].metadata["verification_state"], "pwc_official")
        self.assertTrue(repositories[0].metadata["is_official_claim"])
        self.assertEqual(result.data["appearances"][0].venue, "NeurIPS 2017")
        self.assertEqual(result.data["appearances"][0].conference_year, 2017)
        self.assertEqual(result.data["appearances"][0].provider, "papers_with_code")

    async def test_maps_gemma_project_and_bounded_hf_signals(self) -> None:
        body = {
            "id": "102601",
            "arxiv_id": "2607.02770",
            "proceeding": None,
            "repositories": [
                {
                    "id": "173206",
                    "url": "https://github.com/google-deepmind/gemma",
                    "is_official": True,
                }
            ],
            "project_pages": [
                {
                    "id": "13306",
                    "url": "https://deepmind.google/models/gemma/gemma-4/",
                    "is_official": True,
                }
            ],
            "hf_models": [
                "https://huggingface.co/google/gemma-4-31B-it",
                "https://huggingface.co/google/gemma-4-12B-it",
                "https://huggingface.co/google/gemma-4-4B-it",
                "https://huggingface.co/community/fourth-model",
            ],
            "hf_datasets": ["https://huggingface.co/datasets/google/gemma-4-evals"],
            "hf_spaces": ["https://huggingface.co/spaces/google/gemma-4-demo"],
        }
        async with self.client(body) as client:
            result = await PapersWithCodeConnector(client=client).fetch(
                self.paper("Gemma 4 Technical Report", "2607.02770")
            )

        resources = result.data["resources"]
        self.assertIn("google-deepmind/gemma", {item.provider_id for item in resources})
        self.assertIn(
            "https://deepmind.google/models/gemma/gemma-4/",
            {item.url for item in resources},
        )
        models = [item for item in resources if item.kind is ArtifactKind.MODEL]
        self.assertEqual(len(models), 3)
        self.assertTrue(all(item.metadata["is_official_claim"] is False for item in models))
        self.assertEqual(result.data["hf_counts"]["models"], 4)
        self.assertEqual(set(result.data), {"resources", "appearances", "hf_counts", "cache_revision"})

    async def test_synthetic_single_official_repository_stays_unverified(self) -> None:
        body = {
            "id": "mixtral",
            "arxiv_id": "2401.04088",
            "repositories": [{
                "id": "generated",
                "url": "https://github.com/pwc-1/Paper-9",
                "is_official": True,
            }],
            "project_pages": [],
            "hf_models": [],
            "hf_datasets": [],
            "hf_spaces": [],
        }
        async with self.client(body) as client:
            result = await PapersWithCodeConnector(client=client).fetch(
                self.paper("Mixtral of Experts", "2401.04088")
            )

        repository = next(
            item for item in result.data["resources"]
            if item.kind is ArtifactKind.REPOSITORY
        )
        self.assertEqual(repository.metadata["verification_state"], "unverified")
        self.assertIn("auto-generated", repository.metadata["reason"])

    async def test_multiple_official_repository_claims_remain_unverified(self) -> None:
        body = {
            "id": "llava",
            "arxiv_id": "2408.03326",
            "repositories": [
                {
                    "id": "expected",
                    "url": "https://github.com/evolvinglmms-lab/lmms-eval",
                    "is_official": True,
                },
                {
                    "id": "wrong-auto",
                    "url": "https://github.com/mindspore-scientific-2/code-14",
                    "is_official": True,
                },
            ],
            "project_pages": [],
            "hf_models": [],
            "hf_datasets": [],
            "hf_spaces": [],
        }
        async with self.client(body) as client:
            result = await PapersWithCodeConnector(client=client).fetch(
                self.paper("LLaVA-OneVision: Easy Visual Task Transfer", "2408.03326")
            )

        repositories = [
            item for item in result.data["resources"]
            if item.kind is ArtifactKind.REPOSITORY
        ]
        self.assertEqual(len(repositories), 2)
        self.assertTrue(
            all(item.metadata["verification_state"] == "unverified" for item in repositories)
        )
        self.assertIn("multiple repositories", repositories[0].metadata["reason"])

    async def test_preprint_and_company_research_labels_are_not_conferences(self) -> None:
        for proceeding in ("Preprint 2023", "arXiv 2023", "Google Research 2022"):
            body = {
                "id": "report",
                "arxiv_id": "2303.08774",
                "proceeding": proceeding,
                "repositories": [],
                "project_pages": [],
                "hf_models": [],
                "hf_datasets": [],
                "hf_spaces": [],
            }
            with self.subTest(proceeding=proceeding):
                async with self.client(body) as client:
                    result = await PapersWithCodeConnector(client=client).fetch(
                        self.paper("GPT-4 Technical Report", "2303.08774")
                    )
                self.assertTrue(result.is_empty)

    async def test_splits_presentation_from_venue(self) -> None:
        body = {
            "id": "sam2",
            "arxiv_id": "2408.00714",
            "proceeding": "ICLR 2025 Oral",
            "conference_slug": "iclr-2025",
            "repositories": [],
            "project_pages": [],
            "hf_models": [],
            "hf_datasets": [],
            "hf_spaces": [],
        }
        async with self.client(body) as client:
            result = await PapersWithCodeConnector(client=client).fetch(
                self.paper("SAM 2", "2408.00714")
            )

        appearance = result.data["appearances"][0]
        self.assertEqual(appearance.venue, "ICLR 2025")
        self.assertEqual(appearance.presentation_types, ("Oral",))
        self.assertIn("presentation", appearance.field_evidence)

    async def test_404_is_empty_and_rate_limit_uses_shared_error_taxonomy(self) -> None:
        async with self.status_client(404) as client:
            result = await PapersWithCodeConnector(client=client).fetch(
                self.paper("Missing", "2601.00001")
            )
        self.assertTrue(result.is_empty)

        async with self.status_client(429, headers={"retry-after": "12"}) as client:
            with self.assertRaises(ConnectorRequestError) as caught:
                await PapersWithCodeConnector(client=client).fetch(
                    self.paper("Limited", "2601.00002")
                )
        self.assertEqual(caught.exception.code, SourceErrorCode.RATE_LIMITED)
        self.assertEqual(caught.exception.retry_after_seconds, 12)

    async def test_rejects_mismatched_corrupt_and_oversized_responses(self) -> None:
        async with self.client({"arxiv_id": "2601.99999"}) as client:
            with self.assertRaises(ConnectorRequestError):
                await PapersWithCodeConnector(client=client).fetch(
                    self.paper("Mismatch", "2601.00003")
                )

        async with httpx.AsyncClient(
            base_url="https://paperswithcode.co",
            transport=httpx.MockTransport(
                lambda request: httpx.Response(200, content=b"not-json", request=request)
            ),
        ) as client:
            with self.assertRaises(ConnectorRequestError):
                await PapersWithCodeConnector(client=client).fetch(
                    self.paper("Corrupt", "2601.00004")
                )

        async with self.client({"arxiv_id": "2601.00005", "padding": "x" * 200}) as client:
            with self.assertRaises(ConnectorRequestError):
                await PapersWithCodeConnector(client=client, max_response_bytes=100).fetch(
                    self.paper("Large", "2601.00005")
                )

    async def test_connector_timeout_does_not_depend_on_engine_timeout(self) -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            await asyncio.sleep(0.03)
            return httpx.Response(200, json={"arxiv_id": "2601.00006"}, request=request)

        async with httpx.AsyncClient(
            base_url="https://paperswithcode.co",
            transport=httpx.MockTransport(handler),
        ) as client:
            with self.assertRaises(TimeoutError):
                await PapersWithCodeConnector(client=client, timeout_seconds=0.01).fetch(
                    self.paper("Slow", "2601.00006")
                )

    @staticmethod
    def client(body: dict[str, object]) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url="https://paperswithcode.co",
            transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json=body, request=request)
            ),
        )

    @staticmethod
    def status_client(
        status: int,
        *,
        headers: dict[str, str] | None = None,
    ) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url="https://paperswithcode.co",
            transport=httpx.MockTransport(
                lambda request: httpx.Response(
                    status,
                    headers=headers,
                    request=request,
                )
            ),
        )

    @staticmethod
    def paper(title: str, arxiv_id: str) -> PaperIdentity:
        return PaperIdentity(
            context_id=f"paper_{arxiv_id.replace('.', '_')}",
            title=title,
            arxiv_id=arxiv_id,
        )


if __name__ == "__main__":
    unittest.main()
