from __future__ import annotations

import unittest

from packages.connectors import FakeConnector
from packages.domain import ArtifactKind, PaperIdentity, ResearchArtifact
from packages.orchestration import ArtifactOrchestrationPolicy


class ArtifactOrchestrationPolicyTests(unittest.IsolatedAsyncioTestCase):
    async def test_skips_github_when_hf_has_repository(self) -> None:
        hf = FakeConnector(
            "hugging_face",
            data={"resources": (self.repository("hf/repo"),)},
        )
        github = FakeConnector("github_repository", data={"resources": (self.repository("gh/repo"),)})

        payloads = await ArtifactOrchestrationPolicy(hf, github).fetch(self.paper())

        self.assertEqual(len(payloads), 1)
        self.assertEqual(github.call_count, 0)

    async def test_calls_github_once_when_hf_has_no_repository(self) -> None:
        hf = FakeConnector("hugging_face", data={"resources": ()})
        github = FakeConnector("github_repository", data={"resources": (self.repository("gh/repo"),)})

        payloads = await ArtifactOrchestrationPolicy(hf, github).fetch(self.paper())

        self.assertEqual(len(payloads), 2)
        self.assertEqual(github.call_count, 1)

    async def test_calls_github_when_hf_repository_was_added_automatically(self) -> None:
        hf = FakeConnector(
            "hugging_face",
            data={"resources": (self.repository("wrong/auto", added_by="auto"),)},
        )
        github = FakeConnector("github_repository", data={"resources": (self.repository("gh/repo"),)})

        payloads = await ArtifactOrchestrationPolicy(hf, github).fetch(self.paper())

        self.assertEqual(len(payloads), 2)
        self.assertEqual(github.call_count, 1)

    @staticmethod
    def repository(provider_id: str, added_by: str | None = None) -> ResearchArtifact:
        return ResearchArtifact(
            kind=ArtifactKind.REPOSITORY,
            provider_id=provider_id,
            url=f"https://github.com/{provider_id}",
            metadata={"added_by": added_by} if added_by else {},
        )

    @staticmethod
    def paper() -> PaperIdentity:
        return PaperIdentity("paper_1", "Example Paper", "2504.20438")


if __name__ == "__main__":
    unittest.main()
