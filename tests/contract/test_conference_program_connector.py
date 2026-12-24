from __future__ import annotations

import unittest

import httpx

from packages.connectors import ConferenceProgramConnector
from packages.connectors.errors import ConnectorRequestError
from packages.domain import PaperIdentity, PublicationAppearance, SourceErrorCode, SourcePayload


class ConferenceProgramConnectorTests(unittest.IsolatedAsyncioTestCase):
    async def test_discovers_one_exact_official_program_when_publication_sources_are_empty(self) -> None:
        title = "Exact Program-Only Paper"

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "eccv.ecva.net" and request.url.path.endswith("papers.html"):
                return httpx.Response(
                    200,
                    text=f'<a href="/virtual/2024/poster/73">{title}</a>',
                    request=request,
                )
            if request.url.host == "eccv.ecva.net" and request.url.path.endswith("/poster/73"):
                return httpx.Response(
                    200,
                    text=f"<main><h1>{title}</h1><p>Poster</p><h3>Abstract</h3></main>",
                    request=request,
                )
            return httpx.Response(404, request=request)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await ConferenceProgramConnector(client=client).fetch_with_context(
                PaperIdentity("paper", title, "2407.00001"),
                {},
            )

        appearance = result.data["appearances"][0]
        self.assertEqual(appearance.venue, "ECCV 2024")
        self.assertEqual(appearance.presentation_types, ("Poster",))
        self.assertEqual(appearance.provider, "conference_program")

    async def test_discovers_official_program_when_openalex_only_has_a_repository(self) -> None:
        title = "Exact NeurIPS Paper"

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "neurips.cc" and request.url.path.endswith("papers.html"):
                return httpx.Response(
                    200,
                    text=f'<a href="/virtual/2017/poster/81">{title}</a>',
                    request=request,
                )
            if request.url.host == "neurips.cc" and request.url.path.endswith("/poster/81"):
                return httpx.Response(
                    200,
                    text=f"<main><h1>{title}</h1><p>Poster</p><h3>Abstract</h3></main>",
                    request=request,
                )
            return httpx.Response(404, request=request)

        repository_appearance = PublicationAppearance(
            provider="openalex",
            provider_id="W1",
            venue="Institutional Repository",
            venue_id="S1",
            presentation_type=None,
            track=None,
            decision=None,
            url="https://repository.example/paper",
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await ConferenceProgramConnector(client=client).fetch_with_context(
                PaperIdentity("paper", title, "1705.00001"),
                {
                    "openalex": SourcePayload(
                        "openalex",
                        {"appearances": (repository_appearance,)},
                        repository_appearance.url,
                    )
                },
            )

        self.assertEqual(result.data["appearances"][0].venue, "NEURIPS 2017")

    async def test_discovers_official_program_when_dblp_only_has_a_later_journal(self) -> None:
        title = "Exact Historical ICML Paper"

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "icml.cc" and request.url.path.endswith("papers.html"):
                return httpx.Response(
                    200,
                    text=f'<a href="/virtual/2018/poster/91">{title}</a>',
                    request=request,
                )
            if request.url.host == "icml.cc" and request.url.path.endswith("/poster/91"):
                return httpx.Response(
                    200,
                    text=f"<main><h1>{title}</h1><p>Poster</p><h3>Abstract</h3></main>",
                    request=request,
                )
            return httpx.Response(404, request=request)

        journal = PublicationAppearance(
            provider="dblp",
            provider_id="journals/example/19",
            venue="Example Journal 2019",
            venue_id="Example Journal",
            presentation_type=None,
            track=None,
            decision=None,
            url="https://dblp.org/rec/journals/example/19",
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await ConferenceProgramConnector(client=client).fetch_with_context(
                PaperIdentity("paper", title, "1802.00001"),
                {"dblp": SourcePayload("dblp", {"appearances": (journal,)}, journal.url)},
            )

        self.assertEqual(result.data["appearances"][0].venue, "ICML 2018")


    async def test_iccv_2017_is_metadata_only_without_guessing_presentation(self) -> None:
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return httpx.Response(500)

        appearance = PublicationAppearance(
            provider="dblp", provider_id="iccv-2017", venue="ICCV 2017",
            venue_id="conf/iccv/2017", presentation_type=None, track=None,
            decision=None, url="https://dblp.org/db/conf/iccv/iccv2017.html",
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await ConferenceProgramConnector(client=client).fetch_with_context(
                PaperIdentity("paper", "Exact Paper Title", "1701.00001"),
                {"dblp": SourcePayload("dblp", {"appearances": (appearance,)}, appearance.url)},
            )

        self.assertEqual(result.data["program_support"]["status"], "metadata_only")
        self.assertIn("ICCV2017", result.provenance_url)
        self.assertEqual(calls, 0)

    async def test_iccv_even_year_is_explicitly_not_held(self) -> None:
        appearance = PublicationAppearance(
            provider="dblp", provider_id="bad", venue="ICCV 2024",
            venue_id="bad", presentation_type=None, track=None, decision=None,
            url="https://example.org/bad",
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(500))) as client:
            result = await ConferenceProgramConnector(client=client).fetch_with_context(
                PaperIdentity("paper", "Exact Paper Title", "2401.00001"),
                {"dblp": SourcePayload("dblp", {"appearances": (appearance,)}, appearance.url)},
            )
        self.assertEqual(result.data["program_support"]["status"], "not_held")

    async def test_eccv_2024_uses_verified_ecva_program(self) -> None:
        title = "Exact ECCV Paper"

        def handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.url.host, "eccv.ecva.net")
            if request.url.path.endswith("papers.html"):
                return httpx.Response(200, text=f'<a href="/virtual/2024/poster/42">{title}</a>')
            return httpx.Response(200, text=f"<h1>{title}</h1><p>2024 Poster</p><h3>Abstract</h3>")

        appearance = PublicationAppearance(
            provider="dblp", provider_id="eccv-2024", venue="ECCV 2024",
            venue_id="conf/eccv/2024", presentation_type=None, track=None,
            decision=None, url="https://dblp.org/db/conf/eccv/eccv2024.html",
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await ConferenceProgramConnector(client=client).fetch_with_context(
                PaperIdentity("paper", title, "2401.00001"),
                {"dblp": SourcePayload("dblp", {"appearances": (appearance,)}, appearance.url)},
            )
        self.assertEqual(result.data["appearances"][0].presentation_types, ("Poster",))
        self.assertIn("eccv.ecva.net/virtual/2024/poster/42", result.provenance_url)

    async def test_eccv_2026_is_held_but_program_is_not_yet_supported(self) -> None:
        appearance = PublicationAppearance(
            provider="dblp", provider_id="eccv-2026", venue="ECCV 2026",
            venue_id="conf/eccv/2026", presentation_type=None, track=None,
            decision=None, url="https://eccv.ecva.net/Conferences/2026",
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(500))) as client:
            result = await ConferenceProgramConnector(client=client).fetch_with_context(
                PaperIdentity("paper", "Future ECCV Paper", "2601.00001"),
                {"dblp": SourcePayload("dblp", {"appearances": (appearance,)}, appearance.url)},
            )
        self.assertEqual(result.data["program_support"]["status"], "unavailable")

    async def test_maps_official_presentation_and_media_for_tstar(self) -> None:
        listing = """
        <a href="/virtual/2025/poster/34465">
          Re-thinking Temporal Search for Long-Form Video Understanding
        </a>
        """
        detail = """
        <nav>Workshops Oral Spotlight Poster</nav>
        <title>Re-thinking Temporal Search for Long-Form Video Understanding</title>
        <main><h1>Re-thinking Temporal Search for Long-Form Video Understanding</h1>
        <p>2025 Poster</p>
        <a href="/media/PosterPDFs/CVPR%202025/34465.png">Poster</a>
        <iframe src="https://www.youtube.com/embed/example"></iframe>
        <h3>Abstract</h3></main>
        """

        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "HEAD":
                content_type = "image/png" if "PosterPDFs" in request.url.path else "text/html"
                return httpx.Response(200, headers={"content-type": content_type})
            if request.url.path.endswith("papers.html"):
                return httpx.Response(200, text=listing)
            if request.url.path.endswith("/poster/34465"):
                return httpx.Response(200, text=detail)
            return httpx.Response(404)

        appearance = PublicationAppearance(
            provider="papers_with_code",
            provider_id="2504.02259",
            venue="CVPR 2025",
            venue_id="cvpr-2025",
            presentation_type=None,
            track=None,
            decision=None,
            url="https://openaccess.thecvf.com/tstar",
            publication_status="published",
        )
        context = {
            "papers_with_code": SourcePayload(
                "papers_with_code",
                {"appearances": (appearance,)},
                appearance.url,
            )
        }
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await ConferenceProgramConnector(client=client).fetch_with_context(
                PaperIdentity(
                    "paper_2504_02259",
                    "T*: Re-thinking Temporal Search for Long-Form Video Understanding",
                    "2504.02259",
                ),
                context,
            )

        mapped = result.data["appearances"][0]
        self.assertEqual(mapped.presentation_types, ("Poster",))
        self.assertEqual(mapped.venue_scope, "Main conference")
        self.assertEqual(
            {item.kind.value for item in result.data["resources"]},
            {"poster", "video"},
        )
        self.assertTrue(
            all(
                item.metadata["verification_state"] == "official_program"
                for item in result.data["resources"]
            )
        )

    async def test_does_not_treat_global_navigation_as_paper_metadata(self) -> None:
        listing = '<a href="/virtual/2025/poster/1">Exact Paper Title</a>'
        detail = """
        <title>Exact Paper Title</title>
        <nav>
          <a href="/virtual/2025/events/SpotlightPosters">Workshops Oral Spotlight Highlight Poster</a>
        </nav>
        <main><h1>Exact Paper Title</h1><p>2025 Poster</p><h3>Abstract</h3></main>
        """

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                text=listing if request.url.path.endswith("papers.html") else detail,
            )

        appearance = PublicationAppearance(
            provider="papers_with_code",
            provider_id="paper",
            venue="CVPR 2025",
            venue_id="cvpr-2025",
            presentation_type=None,
            track=None,
            decision=None,
            url="https://example.org/paper",
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await ConferenceProgramConnector(client=client).fetch_with_context(
                PaperIdentity("paper", "Exact Paper Title", "2501.00001"),
                {
                    "papers_with_code": SourcePayload(
                        "papers_with_code",
                        {"appearances": (appearance,)},
                        appearance.url,
                    )
                },
            )

        mapped = result.data["appearances"][0]
        self.assertEqual(mapped.presentation_types, ("Poster",))
        self.assertEqual(mapped.venue_scope, "Main conference")
        self.assertEqual(result.data["resources"], ())

    async def test_supports_generic_workshop_route_without_inventing_poster(self) -> None:
        title = "Paper2Poster: Towards Multimodal Poster Automation from Scientific Papers"
        listing = f'<a href="/virtual/2025/49313">{title}</a>'
        detail = f"""
        <nav>Orals Posters Workshops</nav>
        <main><p>Oral in Workshop: Multi-Agent Systems</p><h1>{title}</h1>
        <p>Oral in Workshop: Multi-Agent Systems</p><h3>Abstract</h3></main>
        """

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text=listing if request.url.path.endswith("papers.html") else detail)

        appearance = PublicationAppearance(
            provider="openreview",
            provider_id="workshop",
            venue="ICML 2025 Workshop",
            venue_id="ICML.cc/2025/Workshop/MAS",
            presentation_type=None,
            track=None,
            decision="Accept",
            url="https://openreview.net/forum?id=workshop",
            venue_scope="Workshop",
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await ConferenceProgramConnector(client=client).fetch_with_context(
                PaperIdentity("paper", title, "2505.21497"),
                {"openreview": SourcePayload("openreview", {"appearances": (appearance,)}, appearance.url)},
            )

        mapped = result.data["appearances"][0]
        self.assertEqual(mapped.venue_scope, "Workshop")
        self.assertEqual(mapped.presentation_types, ("Oral",))
        self.assertEqual(mapped.field_evidence["scope"][0]["verification_state"], "official_program")

    async def test_iclr_workshop_uses_exact_title_official_search_fallback(self) -> None:
        title = "Mixture-of-Mamba: Enhancing Multi-Modal State-Space Models with Modality-Aware Sparsity"
        search = f'<a href="/virtual/2025/workshop/23996">{title}</a>'
        workshop = f'<a href="/virtual/2025/33487">{title}</a>'
        detail = f"""
        <main><p>Poster in Workshop: World Models</p><h1>{title}</h1>
        <p>Poster in Workshop: World Models</p><h3>Abstract</h3></main>
        """

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("papers.html"):
                return httpx.Response(200, text="<html></html>", request=request)
            if request.url.path.endswith("/search"):
                return httpx.Response(200, text=search, request=request)
            if request.url.path.endswith("/workshop/23996"):
                return httpx.Response(200, text=workshop, request=request)
            return httpx.Response(200, text=detail, request=request)

        appearance = PublicationAppearance(
            provider="openreview", provider_id="workshop", venue="ICLR 2025 Workshop",
            venue_id="ICLR.cc/2025/Workshop/WorldModels", presentation_type=None,
            track=None, decision="Accept", url="https://openreview.net/forum?id=workshop",
            venue_scope="Workshop",
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await ConferenceProgramConnector(client=client).fetch_with_context(
                PaperIdentity("paper", title, "2501.16295"),
                {"openreview": SourcePayload("openreview", {"appearances": (appearance,)}, appearance.url)},
            )

        mapped = result.data["appearances"][0]
        self.assertEqual(mapped.venue_scope, "Workshop")
        self.assertEqual(mapped.presentation_types, ("Poster",))
        self.assertIn("/virtual/2025/33487", mapped.url)

    async def test_discovers_iclr_workshop_when_publication_indexes_are_empty(self) -> None:
        title = "Program-Only Workshop Paper"
        search = f'<a href="/virtual/2025/workshop/23996">{title}</a>'
        workshop = f'<a href="/virtual/2025/33487">{title}</a>'
        detail = f"""
        <main><h1>{title}</h1><p>Poster in Workshop: World Models</p>
        <h3>Abstract</h3></main>
        """

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.host != "iclr.cc":
                return httpx.Response(404, request=request)
            if request.url.path.endswith("papers.html"):
                return httpx.Response(200, text="<html></html>", request=request)
            if request.url.path.endswith("/search"):
                return httpx.Response(200, text=search, request=request)
            if request.url.path.endswith("/workshop/23996"):
                return httpx.Response(200, text=workshop, request=request)
            if request.url.path.endswith("/33487"):
                return httpx.Response(200, text=detail, request=request)
            return httpx.Response(404, request=request)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await ConferenceProgramConnector(client=client).fetch_with_context(
                PaperIdentity("paper", title, "2501.00001"),
                {},
            )

        mapped = result.data["appearances"][0]
        self.assertEqual(mapped.venue, "ICLR 2025")
        self.assertEqual(mapped.venue_scope, "Workshop")
        self.assertEqual(mapped.presentation_types, ("Poster",))
        self.assertIn("/virtual/2025/33487", mapped.url)

    async def test_iclr_search_rate_limit_is_not_misreported_as_empty(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("papers.html"):
                return httpx.Response(200, text="<html></html>", request=request)
            return httpx.Response(429, text="rate limited", request=request)

        appearance = PublicationAppearance(
            provider="openreview", provider_id="workshop", venue="ICLR 2025 Workshop",
            venue_id="ICLR.cc/2025/Workshop/Test", presentation_type=None,
            track=None, decision="Accept", url="https://openreview.net/forum?id=x",
            venue_scope="Workshop",
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with self.assertRaises(ConnectorRequestError) as raised:
                await ConferenceProgramConnector(client=client).fetch_with_context(
                    PaperIdentity("paper", "Exact Paper Title", "2501.00001"),
                    {"openreview": SourcePayload("openreview", {"appearances": (appearance,)}, appearance.url)},
                )
        self.assertEqual(raised.exception.code, SourceErrorCode.RATE_LIMITED)

    async def test_discovery_rate_limit_is_not_misreported_as_empty(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "iclr.cc" and request.url.path.endswith("/search"):
                return httpx.Response(429, text="rate limited", request=request)
            return httpx.Response(404, request=request)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with self.assertRaises(ConnectorRequestError) as raised:
                await ConferenceProgramConnector(client=client).fetch_with_context(
                    PaperIdentity("paper", "Unknown Exact Paper", "2501.00001"),
                    {},
                )

        self.assertEqual(raised.exception.code, SourceErrorCode.RATE_LIMITED)

    async def test_media_validation_failure_does_not_break_publication_metadata(self) -> None:
        listing = '<a href="/virtual/2025/poster/2">Exact Paper Title</a>'
        detail = '<h1>Exact Paper Title</h1><p>Poster</p><a href="/poster.pdf">Poster</a><iframe src="https://www.youtube.com/embed/talk"></iframe><h3>Abstract</h3>'
        head_requests: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "HEAD":
                head_requests.append(str(request.url))
                return httpx.Response(500)
            return httpx.Response(200, text=listing if request.url.path.endswith("papers.html") else detail)

        appearance = PublicationAppearance(
            provider="papers_with_code", provider_id="paper", venue="CVPR 2025",
            venue_id="cvpr-2025", presentation_type=None, track=None, decision=None,
            url="https://example.org/paper",
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await ConferenceProgramConnector(client=client).fetch_with_context(
                PaperIdentity("paper", "Exact Paper Title", "2501.00001"),
                {"papers_with_code": SourcePayload("papers_with_code", {"appearances": (appearance,)}, appearance.url)},
            )
        self.assertEqual(result.data["appearances"][0].presentation_types, ("Poster",))
        self.assertEqual(result.data["resources"], ())
        self.assertEqual(len(head_requests), 2)

    async def test_keeps_pdf_poster_and_video_but_excludes_slide_only_link(self) -> None:
        title = "Exact Paper Title"
        listing = f'<a href="/virtual/2025/poster/2">{title}</a>'
        detail = f'''
        <h1>{title}</h1><p>Poster</p>
        <a href="/poster.pdf">Poster</a>
        <a href="/slides.pdf">Slides</a>
        <iframe src="https://www.youtube-nocookie.com/embed/paper-talk"></iframe>
        <h3>Abstract</h3>
        '''

        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "HEAD":
                content_type = "application/pdf" if request.url.path.endswith(".pdf") else "text/html"
                return httpx.Response(200, headers={"content-type": content_type})
            return httpx.Response(
                200,
                text=listing if request.url.path.endswith("papers.html") else detail,
            )

        appearance = PublicationAppearance(
            provider="papers_with_code", provider_id="paper", venue="CVPR 2025",
            venue_id="cvpr-2025", presentation_type=None, track=None, decision=None,
            url="https://example.org/paper",
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await ConferenceProgramConnector(client=client).fetch_with_context(
                PaperIdentity("paper", title, "2501.00001"),
                {"papers_with_code": SourcePayload("papers_with_code", {"appearances": (appearance,)}, appearance.url)},
            )

        resources = result.data["resources"]
        self.assertEqual({item.kind.value for item in resources}, {"poster", "video"})
        poster = next(item for item in resources if item.kind.value == "poster")
        video = next(item for item in resources if item.kind.value == "video")
        self.assertEqual(poster.metadata["media_type"], "pdf")
        self.assertNotIn("slides.pdf", {item.url for item in resources})
        self.assertEqual(video.url, "https://www.youtube.com/watch?v=paper-talk")

    async def test_preserves_oral_and_poster_from_separate_official_pages(self) -> None:
        title = "VideoEspresso: A Large-Scale Chain-of-Thought Dataset"
        listing = (
            f'<a href="/virtual/2025/poster/34170">{title}</a>'
            f'<a href="/virtual/2025/oral/35381">{title}</a>'
        )
        poster = f"<h1>{title}</h1><p>2025 Poster</p><h3>Abstract</h3>"
        oral = f"<h1>{title}</h1><p>2025 Oral</p><h3>Abstract</h3>"

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("papers.html"):
                return httpx.Response(200, text=listing)
            return httpx.Response(200, text=oral if "/oral/" in request.url.path else poster)

        appearance = PublicationAppearance(
            provider="papers_with_code", provider_id="paper", venue="CVPR 2025",
            venue_id="cvpr-2025", presentation_type=None, track=None, decision=None,
            url="https://example.org/paper",
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await ConferenceProgramConnector(client=client).fetch_with_context(
                PaperIdentity("paper", title, "2411.14794"),
                {"papers_with_code": SourcePayload("papers_with_code", {"appearances": (appearance,)}, appearance.url)},
            )

        mapped = result.data["appearances"][0]
        self.assertEqual(mapped.presentation_types, ("Oral", "Poster"))
        self.assertIn("/oral/", mapped.url)
        self.assertEqual(len(mapped.field_evidence["presentation"]), 2)

    def test_reads_oral_only_from_matching_official_calendar_block(self) -> None:
        calendar = """
        <div class="content oral">[1:45] Exact Paper Title</div>
        <div class="content spotlight">A Different Paper</div>
        <div class="content oral">Exact Paper Title Extended</div>
        """

        self.assertEqual(
            ConferenceProgramConnector._calendar_presentations(
                calendar,
                "Exact Paper Title",
            ),
            ("Oral",),
        )

    def test_main_program_is_checked_before_a_workshop_program(self) -> None:
        workshop = PublicationAppearance(
            provider="openreview", provider_id="workshop", venue="ICLR 2025 Workshop",
            venue_id="ICLR.cc/2025/Workshop/WRL", presentation_type="Poster",
            track=None, decision=None, url="https://openreview.net/forum?id=workshop",
            venue_scope="Workshop", publication_status="accepted",
        )
        main = PublicationAppearance(
            provider="papers_with_code", provider_id="main", venue="CVPR 2025",
            venue_id="cvpr-2025", presentation_type=None, track=None, decision=None,
            url="https://paperswithcode.co/paper/main", venue_scope="Main conference",
            publication_status="published",
        )

        selected = ConferenceProgramConnector._best_appearance({
            "openreview": SourcePayload("openreview", {"appearances": (workshop,)}, workshop.url),
            "papers_with_code": SourcePayload("papers_with_code", {"appearances": (main,)}, main.url),
        })

        self.assertEqual(selected, main)

    async def test_unsupported_venue_is_empty_without_network_call(self) -> None:
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return httpx.Response(500)

        appearance = PublicationAppearance(
            provider="papers_with_code",
            provider_id="one",
            venue="Unknown Symposium 2025",
            venue_id="unknown",
            presentation_type=None,
            track=None,
            decision=None,
            url="https://example.org/paper",
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await ConferenceProgramConnector(client=client).fetch_with_context(
                PaperIdentity("paper", "Paper", "2501.00001"),
                {
                    "papers_with_code": SourcePayload(
                        "papers_with_code",
                        {"appearances": (appearance,)},
                        appearance.url,
                    )
                },
            )

        self.assertTrue(result.is_empty)
        self.assertEqual(calls, 0)


if __name__ == "__main__":
    unittest.main()
