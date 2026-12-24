from __future__ import annotations

from packages.connectors import GitHubRepositoryConnector, HuggingFacePapersConnector
from packages.domain import ArtifactKind, PaperIdentity, SourcePayload


class ArtifactOrchestrationPolicy:
    """Use HF first; verify automatically inferred repositories with GitHub."""

    def __init__(
        self,
        hugging_face: HuggingFacePapersConnector,
        github_fallback: GitHubRepositoryConnector | None = None,
    ) -> None:
        self._hugging_face = hugging_face
        self._github_fallback = github_fallback

    async def fetch(self, paper: PaperIdentity) -> tuple[SourcePayload, ...]:
        hf_payload = await self._hugging_face.fetch(paper)
        resources = hf_payload.data.get("resources", ())
        has_sufficient_repository = any(
            getattr(resource, "kind", None) is ArtifactKind.REPOSITORY
            and getattr(resource, "metadata", {}).get("added_by") != "auto"
            for resource in resources
        )
        if has_sufficient_repository or self._github_fallback is None:
            return (hf_payload,)
        return (hf_payload, await self._github_fallback.fetch(paper))
