from __future__ import annotations

import unittest

import httpx

from packages.connectors.errors import ConnectorRequestError, raise_for_provider_status
from packages.domain import SourceErrorCode


class ConnectorErrorTests(unittest.TestCase):
    def test_rate_limit_preserves_retry_after(self) -> None:
        response = self.response(429, {"retry-after": "12"})

        with self.assertRaises(ConnectorRequestError) as caught:
            raise_for_provider_status(response, "semantic_scholar")

        self.assertEqual(caught.exception.code, SourceErrorCode.RATE_LIMITED)
        self.assertEqual(caught.exception.retry_after_seconds, 12)

    def test_github_exhausted_limit_is_rate_limited(self) -> None:
        response = self.response(403, {"x-ratelimit-remaining": "0"})

        with self.assertRaises(ConnectorRequestError) as caught:
            raise_for_provider_status(response, "github_repository")

        self.assertEqual(caught.exception.code, SourceErrorCode.RATE_LIMITED)

    def test_authentication_and_provider_failure_are_distinct(self) -> None:
        cases = (
            (401, SourceErrorCode.AUTHENTICATION_FAILED),
            (503, SourceErrorCode.PROVIDER_UNAVAILABLE),
            (422, SourceErrorCode.REQUEST_REJECTED),
        )
        for status, expected in cases:
            with self.subTest(status=status):
                with self.assertRaises(ConnectorRequestError) as caught:
                    raise_for_provider_status(self.response(status), "provider")
                self.assertEqual(caught.exception.code, expected)

    @staticmethod
    def response(status: int, headers: dict[str, str] | None = None) -> httpx.Response:
        request = httpx.Request("GET", "https://example.test/resource")
        return httpx.Response(status, headers=headers, request=request)


if __name__ == "__main__":
    unittest.main()
