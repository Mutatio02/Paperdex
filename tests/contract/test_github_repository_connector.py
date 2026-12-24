from __future__ import annotations

import base64
import unittest

import httpx

from packages.connectors import GitHubRepositoryConnector
from packages.domain import ArtifactKind, PaperIdentity, ResearchArtifact, SourcePayload


class GitHubRepositoryConnectorTests(unittest.IsolatedAsyncioTestCase):
    async def test_paper_and_readme_reciprocity_without_independent_evidence_is_candidate(self) -> None:
        paper_html = '<a href="https://github.com/hustvl/PixelHacker">code</a>'
        async with self.github_client({
            "hustvl/PixelHacker": "PixelHacker 2504.20438",
        }) as client, self.paper_client(paper_html) as paper_client:
            result = await GitHubRepositoryConnector(
                token="test", client=client, paper_client=paper_client
            ).fetch(self.paper())

        artifact = result.data["resources"][0]
        self.assertEqual(artifact.kind, ArtifactKind.REPOSITORY)
        self.assertEqual(artifact.provider_id, "hustvl/PixelHacker")
        self.assertEqual(artifact.metadata["verification_state"], "index_linked")
        self.assertEqual(
            artifact.metadata["relationship"],
            "paper_readme_reciprocal_candidate",
        )
        self.assertIn("/html/2504.20438", result.provenance_url)

    async def test_ambiguous_reciprocal_links_return_empty(self) -> None:
        paper_html = """
            <a href="https://github.com/hustvl/PixelHacker">code</a>
            <a href="https://github.com/copy/PixelHacker">mirror</a>
        """
        async with self.github_client({
            "hustvl/PixelHacker": "2504.20438",
            "copy/PixelHacker": "2504.20438",
        }) as client, self.paper_client(paper_html) as paper_client:
            result = await GitHubRepositoryConnector(
                token="test", client=client, paper_client=paper_client
            ).fetch(self.paper())

        self.assertTrue(result.is_empty)

    async def test_one_way_paper_link_is_not_enough(self) -> None:
        paper_html = '<a href="https://github.com/community/PixelHacker">code</a>'
        async with self.github_client({
            "community/PixelHacker": "An unrelated implementation",
        }) as client, self.paper_client(paper_html) as paper_client:
            result = await GitHubRepositoryConnector(
                token="test", client=client, paper_client=paper_client
            ).fetch(self.paper())

        self.assertTrue(result.is_empty)

    async def test_explicit_arxiv_abstract_source_code_claim_is_paper_linked(self) -> None:
        paper_html = (
            "The source code for this work is publicly available at "
            '<a href="https://github.com/Div290/BEEM1">GitHub</a>.'
        )
        async with self.github_client({
            "Div290/BEEM1": "Early exit experiments without a paper backlink",
        }) as client, self.paper_client(paper_html) as paper_client:
            result = await GitHubRepositoryConnector(
                token="test", client=client, paper_client=paper_client
            ).fetch(
                PaperIdentity(
                    "paper_2502_00745",
                    "BEEM: Boosting Performance of Early Exit DNNs using Multi-Exit Classifiers as Experts",
                    "2502.00745",
                )
            )

        artifact = result.data["resources"][0]
        self.assertEqual(artifact.provider_id, "Div290/BEEM1")
        self.assertEqual(artifact.metadata["verification_state"], "paper_linked")
        self.assertEqual(artifact.metadata["relationship"], "paper_declared_source_code")

    async def test_cross_checks_repository_candidates_already_found_by_indexes(self) -> None:
        repository = ResearchArtifact(
            ArtifactKind.REPOSITORY,
            "longvideohaystack/tstar",
            "https://github.com/longvideohaystack/tstar",
        )
        context = {
            source: SourcePayload(source, {"resources": (repository,)}, "https://example.org")
            for source in ("hugging_face", "papers_with_code")
        }
        async with self.github_client({
            "longvideohaystack/tstar": "T* paper: https://arxiv.org/abs/2504.02259",
        }) as client, self.paper_client("<html></html>") as paper_client:
            result = await GitHubRepositoryConnector(
                token="test", client=client, paper_client=paper_client
            ).fetch_with_context(
                PaperIdentity(
                    "paper_2504_02259",
                    "T*: Re-thinking Temporal Search for Long-Form Video Understanding",
                    "2504.02259",
                ),
                context,
            )

        artifact = result.data["resources"][0]
        self.assertEqual(artifact.provider_id, "longvideohaystack/tstar")
        self.assertEqual(artifact.metadata["verification_state"], "cross_confirmed")
        self.assertEqual(artifact.metadata["evidence_sources"], ("hugging_face", "papers_with_code"))

    async def test_merges_paper_and_index_repository_evidence_case_insensitively(self) -> None:
        repository = ResearchArtifact(
            ArtifactKind.REPOSITORY,
            "deepseek-ai/deepseek-r1",
            "https://github.com/deepseek-ai/deepseek-r1",
        )
        context = {
            "papers_with_code": SourcePayload(
                "papers_with_code",
                {"resources": (repository,)},
                "https://example.org",
            )
        }
        paper_html = '<a href="https://github.com/deepseek-ai/DeepSeek-R1">code</a>'
        async with self.github_client({
            "deepseek-ai/DeepSeek-R1": "DeepSeek-R1 2501.12948",
        }) as client, self.paper_client(paper_html) as paper_client:
            result = await GitHubRepositoryConnector(
                token="test", client=client, paper_client=paper_client
            ).fetch_with_context(
                PaperIdentity("paper_2501_12948", "DeepSeek-R1", "2501.12948"),
                context,
            )

        artifact = result.data["resources"][0]
        self.assertEqual(artifact.provider_id, "deepseek-ai/DeepSeek-R1")
        self.assertEqual(artifact.metadata["verification_state"], "cross_confirmed")
        self.assertEqual(artifact.metadata["evidence_sources"], ("papers_with_code",))

    async def test_resolves_transferred_repository_before_readme_check(self) -> None:
        repository = ResearchArtifact(
            ArtifactKind.REPOSITORY,
            "longvideohaystack/tstar",
            "https://github.com/longvideohaystack/tstar",
        )
        context = {
            "papers_with_code": SourcePayload(
                "papers_with_code",
                {"resources": (repository,)},
                "https://example.org",
            )
        }
        async with self.github_client(
            {"mll-lab-nu/TStar": "T* https://arxiv.org/abs/2504.02259"},
            aliases={"longvideohaystack/tstar": "mll-lab-nu/TStar"},
        ) as client, self.paper_client("<html></html>") as paper_client:
            result = await GitHubRepositoryConnector(
                token="test", client=client, paper_client=paper_client
            ).fetch_with_context(
                PaperIdentity(
                    "paper_2504_02259",
                    "T*: Re-thinking Temporal Search for Long-Form Video Understanding",
                    "2504.02259",
                ),
                context,
            )

        artifact = result.data["resources"][0]
        self.assertEqual(artifact.provider_id, "mll-lab-nu/TStar")
        self.assertEqual(artifact.url, "https://github.com/mll-lab-nu/TStar")
        self.assertEqual(
            artifact.metadata["replaces_provider_ids"],
            ("longvideohaystack/tstar",),
        )

    async def test_context_candidate_survives_missing_arxiv_html(self) -> None:
        repository = ResearchArtifact(
            ArtifactKind.REPOSITORY,
            "longvideohaystack/tstar",
            "https://github.com/longvideohaystack/tstar",
        )
        context = {
            "papers_with_code": SourcePayload(
                "papers_with_code",
                {"resources": (repository,)},
                "https://example.org",
            )
        }
        async with self.github_client(
            {"mll-lab-nu/TStar": "T* https://arxiv.org/abs/2504.02259"},
            aliases={"longvideohaystack/tstar": "mll-lab-nu/TStar"},
        ) as client, self.paper_client("", status_code=404) as paper_client:
            result = await GitHubRepositoryConnector(
                token="test", client=client, paper_client=paper_client
            ).fetch_with_context(
                PaperIdentity(
                    "paper_2504_02259",
                    "T*: Re-thinking Temporal Search for Long-Form Video Understanding",
                    "2504.02259",
                ),
                context,
            )

        self.assertEqual(
            result.data["resources"][0].provider_id,
            "mll-lab-nu/TStar",
        )

    async def test_bounded_pdf_probe_can_confirm_repository_when_html_has_no_link(self) -> None:
        seen_range: str | None = None

        def paper_handler(request: httpx.Request) -> httpx.Response:
            nonlocal seen_range
            if request.url.path.startswith("/html/"):
                return httpx.Response(200, text="<html>No code link</html>", request=request)
            seen_range = request.headers.get("range")
            return httpx.Response(
                206,
                content=b"/URI(https://github.com/official/PixelHacker)",
                request=request,
            )

        async with self.github_client({
            "official/PixelHacker": "PixelHacker https://arxiv.org/abs/2504.20438",
        }) as client, httpx.AsyncClient(
            base_url="https://arxiv.org",
            transport=httpx.MockTransport(paper_handler),
        ) as paper_client:
            result = await GitHubRepositoryConnector(
                token="test", client=client, paper_client=paper_client
            ).fetch(self.paper())

        artifact = result.data["resources"][0]
        self.assertEqual(artifact.provider_id, "official/PixelHacker")
        self.assertEqual(artifact.metadata["verification_state"], "cross_confirmed")
        self.assertEqual(
            artifact.metadata["discovered_by"],
            "paper_pdf_range_and_github_readme",
        )
        self.assertEqual(seen_range, "bytes=0-1048575")

    async def test_pdf_citations_are_disambiguated_by_unique_reciprocal_link(self) -> None:
        repository = ResearchArtifact(
            ArtifactKind.REPOSITORY,
            "official/PixelHacker",
            "https://github.com/official/PixelHacker",
        )
        context = {
            "papers_with_code": SourcePayload(
                "papers_with_code", {"resources": (repository,)}, "https://example.org"
            )
        }

        def paper_handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.startswith("/html/"):
                return httpx.Response(404, request=request)
            return httpx.Response(
                206,
                content=(
                    b"https://github.com/official/PixelHacker "
                    b"https://github.com/cited/implementation"
                ),
                request=request,
            )

        async with self.github_client({
            "official/PixelHacker": "PixelHacker 2504.20438",
            "cited/implementation": "PixelHacker 2504.20438",
        }) as client, httpx.AsyncClient(
            base_url="https://arxiv.org",
            transport=httpx.MockTransport(paper_handler),
        ) as paper_client:
            result = await GitHubRepositoryConnector(
                token="test", client=client, paper_client=paper_client
            ).fetch_with_context(self.paper(), context)

        self.assertEqual(
            result.data["resources"][0].provider_id,
            "official/PixelHacker",
        )

    async def test_pdf_and_pwc_same_url_can_confirm_when_readme_lacks_paper_link(self) -> None:
        repository = ResearchArtifact(
            ArtifactKind.REPOSITORY,
            "official/PixelHacker",
            "https://github.com/official/PixelHacker",
        )
        context = {
            "papers_with_code": SourcePayload(
                "papers_with_code", {"resources": (repository,)}, "https://example.org"
            )
        }

        def paper_handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.startswith("/html/"):
                return httpx.Response(404, request=request)
            return httpx.Response(
                206,
                content=(
                    b"https://github.com/official/PixelHacker "
                    b"https://github.com/cited/implementation"
                ),
                request=request,
            )

        async with self.github_client({
            "official/PixelHacker": "Model weights and inference code",
            "cited/implementation": "PixelHacker 2504.20438",
        }) as client, httpx.AsyncClient(
            base_url="https://arxiv.org",
            transport=httpx.MockTransport(paper_handler),
        ) as paper_client:
            result = await GitHubRepositoryConnector(
                token="test", client=client, paper_client=paper_client
            ).fetch_with_context(self.paper(), context)

        artifact = result.data["resources"][0]
        self.assertEqual(artifact.provider_id, "official/PixelHacker")
        self.assertEqual(artifact.metadata["verification_state"], "cross_confirmed")
        self.assertEqual(
            artifact.metadata["discovered_by"],
            "paper_pdf_range_and_papers_with_code",
        )

    async def test_pwc_only_readme_citation_stays_index_linked(self) -> None:
        repository = ResearchArtifact(
            ArtifactKind.REPOSITORY,
            "community/example",
            "https://github.com/community/example",
        )
        context = {
            "papers_with_code": SourcePayload(
                "papers_with_code",
                {"resources": (repository,)},
                "https://example.org",
            )
        }
        async with self.github_client({
            "community/example": "PixelHacker 2504.20438",
        }) as client, self.paper_client("<html></html>") as paper_client:
            result = await GitHubRepositoryConnector(
                token="test", client=client, paper_client=paper_client
            ).fetch_with_context(self.paper(), context)

        artifact = result.data["resources"][0]
        self.assertEqual(artifact.metadata["verification_state"], "index_linked")
        self.assertTrue(artifact.metadata["is_official_claim"])

    async def test_ambiguous_pwc_official_claim_cannot_cross_confirm_a_paper_link(self) -> None:
        repository = ResearchArtifact(
            ArtifactKind.REPOSITORY,
            "community/evaluation-suite",
            "https://github.com/community/evaluation-suite",
            metadata={
                "verification_state": "unverified",
                "is_official_claim": True,
            },
        )
        context = {
            "papers_with_code": SourcePayload(
                "papers_with_code",
                {"resources": (repository,)},
                "https://example.org",
            )
        }
        paper_html = '<a href="https://github.com/community/evaluation-suite">evaluation</a>'
        async with self.github_client({
            "community/evaluation-suite": "PixelHacker benchmark 2504.20438",
        }) as client, self.paper_client(paper_html) as paper_client:
            result = await GitHubRepositoryConnector(
                token="test", client=client, paper_client=paper_client
            ).fetch_with_context(self.paper(), context)

        artifact = result.data["resources"][0]
        self.assertEqual(artifact.metadata["verification_state"], "index_linked")
        self.assertNotIn("papers_with_code", artifact.metadata["evidence_sources"])

    async def test_independent_reimplementation_is_explicitly_rejected(self) -> None:
        repository = ResearchArtifact(
            ArtifactKind.REPOSITORY,
            "codelion/pts",
            "https://github.com/codelion/pts",
        )
        context = {
            "papers_with_code": SourcePayload(
                "papers_with_code",
                {"resources": (repository,)},
                "https://example.org",
            )
        }
        readme = (
            "Phi-4 Technical Report 2412.08905. "
            "This is an independent reimplementation; no reference code was released."
        )
        async with self.github_client({"codelion/pts": readme}) as client, self.paper_client(
            "<html></html>"
        ) as paper_client:
            result = await GitHubRepositoryConnector(
                token="test", client=client, paper_client=paper_client
            ).fetch_with_context(
                PaperIdentity("paper_phi4", "Phi-4 Technical Report", "2412.08905"),
                context,
            )

        artifact = result.data["resources"][0]
        self.assertEqual(artifact.metadata["verification_state"], "rejected")
        self.assertIn("independent", artifact.metadata["reason"])

    async def test_project_page_and_readme_can_confirm_repository(self) -> None:
        project = ResearchArtifact(
            ArtifactKind.PROJECT_PAGE,
            "https://project.example/paper",
            "https://project.example/paper",
        )
        context = {
            "papers_with_code": SourcePayload(
                "papers_with_code",
                {"resources": (project,)},
                "https://example.org",
            )
        }
        page_html = '<a href="https://github.com/official/PixelHacker">Code</a>'
        async with self.github_client({
            "official/PixelHacker": "PixelHacker 2504.20438",
        }) as client, self.paper_client_by_url({
            "https://arxiv.org/html/2504.20438": "<html></html>",
            "https://project.example/paper": page_html,
        }) as paper_client:
            result = await GitHubRepositoryConnector(
                token="test", client=client, paper_client=paper_client
            ).fetch_with_context(self.paper(), context)

        artifact = result.data["resources"][0]
        self.assertEqual(artifact.provider_id, "official/PixelHacker")
        self.assertEqual(artifact.metadata["verification_state"], "cross_confirmed")
        self.assertEqual(
            artifact.metadata["discovered_by"],
            "project_page_and_github_readme",
        )

    async def test_pdf_project_page_can_confirm_repository_when_indexes_are_empty(self) -> None:
        paper = PaperIdentity(
            "paper_2602_12281",
            "Scaling Verification Can Be More Effective than Scaling Policy Learning for Vision-Language-Action Alignment",
            "2602.12281",
        )
        async with self.github_client({
            "cover-vla/cover-vla": "Scaling Verification Can Be More Effective than Scaling Policy Learning for Vision-Language-Action Alignment 2602.12281",
        }) as client, self.paper_client_by_url({
            "https://arxiv.org/html/2602.12281": "<html></html>",
            "https://arxiv.org/pdf/2602.12281": "PDF annotation https://cover-vla.github.io",
            "https://cover-vla.github.io": '<a href="https://github.com/cover-vla/cover-vla">Code</a>',
        }) as paper_client:
            result = await GitHubRepositoryConnector(
                token="test", client=client, paper_client=paper_client
            ).fetch_with_context(paper, {})

        artifact = result.data["resources"][0]
        self.assertEqual(artifact.provider_id, "cover-vla/cover-vla")
        self.assertEqual(artifact.metadata["verification_state"], "cross_confirmed")
        self.assertEqual(
            artifact.metadata["discovered_by"],
            "paper_pdf_project_page_and_github_readme",
        )

    async def test_stale_github_pages_search_is_scoped_to_its_owner(self) -> None:
        project = ResearchArtifact(
            ArtifactKind.PROJECT_PAGE,
            "https://llava-vl.github.io/blog/llava-onevision",
            "https://llava-vl.github.io/blog/llava-onevision",
        )
        context = {
            "papers_with_code": SourcePayload(
                "papers_with_code",
                {"resources": (project,)},
                "https://example.org",
            )
        }
        async with self.github_client(
            {"LLaVA-VL/LLaVA-NeXT": "LLaVA-OneVision 2408.03326"},
            search_results={"llava-vl": ("LLaVA-VL/LLaVA-NeXT",)},
        ) as client, self.paper_client_by_url({
            "https://arxiv.org/html/2408.03326": "<html></html>",
        }) as paper_client:
            result = await GitHubRepositoryConnector(
                token="test", client=client, paper_client=paper_client
            ).fetch_with_context(
                PaperIdentity("paper_llava", "LLaVA-OneVision", "2408.03326"),
                context,
            )

        artifact = result.data["resources"][0]
        self.assertEqual(artifact.provider_id, "LLaVA-VL/LLaVA-NeXT")
        self.assertEqual(artifact.metadata["verification_state"], "cross_confirmed")

    async def test_github_pages_host_repository_does_not_create_false_ambiguity(self) -> None:
        project = ResearchArtifact(
            ArtifactKind.PROJECT_PAGE,
            "https://llava-vl.github.io/blog/llava-onevision",
            "https://llava-vl.github.io/blog/llava-onevision",
        )
        context = {
            "papers_with_code": SourcePayload(
                "papers_with_code",
                {"resources": (project,)},
                "https://example.org",
            )
        }
        async with self.github_client(
            {
                "LLaVA-VL/LLaVA-NeXT": "LLaVA-OneVision 2408.03326",
                "LLaVA-VL/blog": "Project page for 2408.03326",
            },
            search_results={
                "llava-vl": (
                    "LLaVA-VL/LLaVA-NeXT",
                    "LLaVA-VL/LLaVA-NeXT",
                    "LLaVA-VL/blog",
                ),
            },
        ) as client, self.paper_client_by_url({
            "https://arxiv.org/html/2408.03326": "<html></html>",
        }) as paper_client:
            result = await GitHubRepositoryConnector(
                token="test", client=client, paper_client=paper_client
            ).fetch_with_context(
                PaperIdentity("paper_llava", "LLaVA-OneVision", "2408.03326"),
                context,
            )

        artifact = result.data["resources"][0]
        self.assertEqual(artifact.provider_id, "LLaVA-VL/LLaVA-NeXT")
        self.assertEqual(artifact.metadata["verification_state"], "cross_confirmed")

    async def test_duplicate_index_candidates_do_not_crowd_out_project_repository(self) -> None:
        project = ResearchArtifact(
            ArtifactKind.PROJECT_PAGE,
            "https://llava-vl.github.io/blog/llava-onevision",
            "https://llava-vl.github.io/blog/llava-onevision",
        )
        wrong_lower = ResearchArtifact(
            ArtifactKind.REPOSITORY,
            "mindspore-scientific-2/code-14",
            "https://github.com/mindspore-scientific-2/code-14",
        )
        wrong_upper = ResearchArtifact(
            ArtifactKind.REPOSITORY,
            "MindSpore-scientific-2/code-14",
            "https://github.com/MindSpore-scientific-2/code-14",
        )
        context = {
            "papers_with_code": SourcePayload(
                "papers_with_code",
                {"resources": (wrong_lower, project)},
                "https://example.org",
            ),
            "hugging_face": SourcePayload(
                "hugging_face",
                {"resources": (wrong_upper,)},
                "https://example.org",
            ),
        }
        async with self.github_client(
            {
                "LLaVA-VL/LLaVA-NeXT": "LLaVA-OneVision 2408.03326",
                "mindspore-scientific-2/code-14": "Community reproduction",
            },
            search_results={"llava-vl": ("LLaVA-VL/LLaVA-NeXT",)},
        ) as client, self.paper_client_by_url({
            "https://arxiv.org/html/2408.03326": "<html></html>",
        }) as paper_client:
            result = await GitHubRepositoryConnector(
                token="test", client=client, paper_client=paper_client
            ).fetch_with_context(
                PaperIdentity("paper_llava", "LLaVA-OneVision", "2408.03326"),
                context,
            )

        artifact = result.data["resources"][0]
        self.assertEqual(artifact.provider_id, "LLaVA-VL/LLaVA-NeXT")
        self.assertEqual(artifact.metadata["verification_state"], "cross_confirmed")

    async def test_title_search_runs_when_indexed_project_page_is_unavailable(self) -> None:
        project = ResearchArtifact(
            ArtifactKind.PROJECT_PAGE,
            "https://project.example/unavailable",
            "https://project.example/unavailable",
        )
        context = {
            "papers_with_code": SourcePayload(
                "papers_with_code",
                {"resources": (project,)},
                "https://example.org",
            )
        }
        async with self.github_client(
            {
                "LLaVA-VL/LLaVA-NeXT": (
                    "Official repository for LLaVA-OneVision: Easy Visual Task "
                    "Transfer 2408.03326"
                ),
            },
            repository_search_results=(
                {
                    "full_name": "LLaVA-VL/LLaVA-NeXT",
                    "description": "Official repository for LLaVA-OneVision",
                    "fork": False,
                    "archived": False,
                    "disabled": False,
                },
            ),
        ) as client, self.paper_client_by_url({
            "https://arxiv.org/html/2408.03326": "<html>No repository link</html>",
        }) as paper_client:
            result = await GitHubRepositoryConnector(
                token="test", client=client, paper_client=paper_client
            ).fetch_with_context(
                PaperIdentity(
                    "paper_llava",
                    "LLaVA-OneVision: Easy Visual Task Transfer",
                    "2408.03326",
                ),
                context,
            )

        artifact = result.data["resources"][0]
        self.assertEqual(artifact.provider_id, "LLaVA-VL/LLaVA-NeXT")
        self.assertEqual(artifact.metadata["verification_state"], "index_linked")
        self.assertIn("github_repository_search", artifact.metadata["evidence_sources"])

    async def test_exact_title_search_recovers_self_declared_official_repository(self) -> None:
        paper = PaperIdentity(
            "paper_2512_02787",
            "Diagnose, Correct, and Learn from Manipulation Failures via Visual Symbols",
            "2512.02787",
        )
        paper_paths: list[str] = []

        def paper_handler(request: httpx.Request) -> httpx.Response:
            paper_paths.append(request.url.path)
            return httpx.Response(200, text="<html>No links</html>", request=request)

        async with self.github_client(
            {
                "x1nyuzhou/ViFailback": (
                    "Official repository for Diagnose, Correct, and Learn from "
                    "Manipulation Failures via Visual Symbols 2512.02787"
                ),
            },
            repository_search_results=(
                {
                    "full_name": "x1nyuzhou/ViFailback",
                    "description": "Official repository for the paper",
                    "fork": False,
                    "archived": False,
                    "disabled": False,
                },
            ),
        ) as client, httpx.AsyncClient(
            base_url="https://arxiv.org",
            transport=httpx.MockTransport(paper_handler),
        ) as paper_client:
            result = await GitHubRepositoryConnector(
                token="test", client=client, paper_client=paper_client
            ).fetch(paper)

        artifact = result.data["resources"][0]
        self.assertEqual(artifact.provider_id, "x1nyuzhou/ViFailback")
        self.assertEqual(artifact.metadata["verification_state"], "index_linked")
        self.assertEqual(
            artifact.metadata["relationship"],
            "repository_search_readme_candidate",
        )
        self.assertIn("github_repository_search", artifact.metadata["evidence_sources"])
        self.assertEqual(
            paper_paths,
            ["/html/2512.02787", "/abs/2512.02787", "/pdf/2512.02787"],
        )

    async def test_arxiv_declared_project_page_recovers_failsafe_repository(self) -> None:
        paper = PaperIdentity(
            "paper_2510_01642",
            "FailSafe: Reasoning and Recovery from Failures in Vision-Language-Action Models",
            "2510.01642",
        )
        abstract_html = (
            '<div class="metatable"><span class="tablecell comments">IROS 2026. '
            'Project Page: <a href="https://jimntu.github.io/FailSafe">this URL</a>'
            '</span></div>'
        )
        project_html = '<a href="https://github.com/Jimntu/FailSafe_code">Code</a>'
        async with self.github_client({
            "Jimntu/FailSafe_code": (
                "FailSafe: Reasoning and Recovery from Failures in "
                "Vision-Language-Action Models arXiv:2510.01642"
            ),
        }) as client, self.paper_client_by_url({
            "https://arxiv.org/html/2510.01642": "<html>No links</html>",
            "https://arxiv.org/abs/2510.01642": abstract_html,
            "https://jimntu.github.io/FailSafe": project_html,
        }) as paper_client:
            result = await GitHubRepositoryConnector(
                token="test", client=client, paper_client=paper_client
            ).fetch(paper)

        artifact = result.data["resources"][0]
        self.assertEqual(artifact.provider_id, "Jimntu/FailSafe_code")
        self.assertEqual(artifact.metadata["verification_state"], "cross_confirmed")
        self.assertIn(
            "arxiv_abstract_project_page",
            artifact.metadata["evidence_sources"],
        )

    async def test_title_search_accepts_implementation_of_claim_after_readme_check(self) -> None:
        paper = PaperIdentity(
            "paper_2510_01642",
            "FailSafe: Reasoning and Recovery from Failures in Vision-Language-Action Models",
            "2510.01642",
        )
        async with self.github_client(
            {
                "Jimntu/FailSafe_code": (
                    "FailSafe: Reasoning and Recovery from Failures in "
                    "Vision-Language-Action Models 2510.01642"
                ),
            },
            repository_search_results=(
                {
                    "full_name": "Jimntu/FailSafe_code",
                    "description": "Implementation of FailSafe Pipeline in ManiSkill Simulator",
                    "fork": False,
                    "archived": False,
                    "disabled": False,
                },
            ),
        ) as client, self.paper_client("<html>No links</html>") as paper_client:
            result = await GitHubRepositoryConnector(
                token="test", client=client, paper_client=paper_client
            ).fetch(paper)

        artifact = result.data["resources"][0]
        self.assertEqual(artifact.provider_id, "Jimntu/FailSafe_code")
        self.assertEqual(artifact.metadata["verification_state"], "index_linked")

    async def test_title_search_ignores_relevant_but_non_official_collections(self) -> None:
        async with self.github_client(
            {"community/paper-list": "PixelHacker 2504.20438"},
            repository_search_results=(
                {
                    "full_name": "community/paper-list",
                    "description": "A reading list of recent AI papers",
                    "fork": False,
                    "archived": False,
                    "disabled": False,
                },
            ),
        ) as client, self.paper_client("<html>No links</html>") as paper_client:
            result = await GitHubRepositoryConnector(
                token="test", client=client, paper_client=paper_client
            ).fetch(self.paper())

        self.assertTrue(result.is_empty)

    async def test_title_search_disambiguates_dependency_links_in_paper_html(self) -> None:
        paper = PaperIdentity(
            "paper_dpo",
            "Direct Preference Optimization: Your Language Model is Secretly a Reward Model",
            "2305.18290",
        )
        paper_html = """
            <a href="https://github.com/CarperAI/trlx">training library</a>
            <a href="https://github.com/kingoflolz/mesh-transformer-jax">dependency</a>
        """
        async with self.github_client(
            {
                "eric-mitchell/direct-preference-optimization": (
                    "Reference implementation for Direct Preference Optimization: "
                    "Your Language Model is Secretly a Reward Model 2305.18290"
                ),
                "CarperAI/trlx": "Includes Direct Preference Optimization 2305.18290",
                "kingoflolz/mesh-transformer-jax": "General training code",
            },
            repository_search_results=(
                {
                    "full_name": "eric-mitchell/direct-preference-optimization",
                    "description": "Reference implementation for DPO",
                    "fork": False,
                    "archived": False,
                    "disabled": False,
                },
            ),
        ) as client, self.paper_client(paper_html) as paper_client:
            result = await GitHubRepositoryConnector(
                token="test", client=client, paper_client=paper_client
            ).fetch(paper)

        artifact = result.data["resources"][0]
        self.assertEqual(
            artifact.provider_id,
            "eric-mitchell/direct-preference-optimization",
        )
        self.assertEqual(artifact.metadata["verification_state"], "index_linked")

    @staticmethod
    def github_client(
        readmes: dict[str, str],
        *,
        aliases: dict[str, str] | None = None,
        search_results: dict[str, tuple[str, ...]] | None = None,
        repository_search_results: tuple[dict[str, object], ...] = (),
    ) -> httpx.AsyncClient:
        aliases = aliases or {}
        search_results = search_results or {}

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/search/repositories":
                return httpx.Response(
                    200,
                    json={"items": list(repository_search_results)},
                    request=request,
                )
            if request.url.path == "/search/code":
                query = request.url.params.get("q", "")
                owner = query.rsplit("org:", 1)[-1] if "org:" in query else ""
                return httpx.Response(
                    200,
                    json={
                        "items": [
                            {"repository": {"full_name": provider_id}}
                            for provider_id in search_results.get(owner, ())
                        ]
                    },
                    request=request,
                )
            provider_id = request.url.path.removeprefix("/repos/")
            is_readme = provider_id.endswith("/readme")
            provider_id = provider_id.removesuffix("/readme")
            canonical_id = aliases.get(provider_id, provider_id)
            if not is_readme:
                if canonical_id not in readmes:
                    return httpx.Response(404, request=request)
                return httpx.Response(
                    200,
                    json={
                        "full_name": canonical_id,
                        "html_url": f"https://github.com/{canonical_id}",
                    },
                    request=request,
                )
            if canonical_id not in readmes:
                return httpx.Response(404, request=request)
            content = base64.b64encode(readmes[canonical_id].encode()).decode()
            return httpx.Response(200, json={"content": content}, request=request)

        return httpx.AsyncClient(
            base_url="https://api.github.com",
            transport=httpx.MockTransport(handler),
        )

    @staticmethod
    def paper_client(html: str, *, status_code: int = 200) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url="https://arxiv.org",
            transport=httpx.MockTransport(
                lambda request: httpx.Response(status_code, text=html, request=request)
            ),
        )

    @staticmethod
    def paper_client_by_url(pages: dict[str, str]) -> httpx.AsyncClient:
        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url not in pages:
                return httpx.Response(404, request=request)
            return httpx.Response(200, text=pages[url], request=request)

        return httpx.AsyncClient(
            base_url="https://arxiv.org",
            transport=httpx.MockTransport(handler),
        )

    @staticmethod
    def paper() -> PaperIdentity:
        return PaperIdentity(
            context_id="paper_2504_20438",
            title="PixelHacker: Image Inpainting with Structural and Semantic Consistency",
            arxiv_id="2504.20438",
        )


if __name__ == "__main__":
    unittest.main()
