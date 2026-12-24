from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from apps.api.app import create_app
from packages.settings import Settings, get_settings


class ProviderKeySettingsTests(TestCase):
    def test_local_keys_are_write_only_and_loaded_on_restart(self):
        key = "dummy-key-for-local-settings-test"
        origin = {"Origin": "http://paperdex.localhost:5173", "Sec-Fetch-Site": "same-origin"}
        with TemporaryDirectory() as directory, patch(
            "packages.settings.provider_keys_path", return_value=Path(directory) / "provider-keys.json"
        ), patch.dict("os.environ", {"GEMINI_API_KEY": ""}):
            # A process environment value overrides the local saved settings.
            client = TestClient(create_app(), client=("127.0.0.1", 54321))
            route = "/api/integrations/keys"
            malformed = client.put(route, json={"gemini_api_key": key + "\n"}, headers=origin)
            self.assertEqual(malformed.status_code, 400)
            self.assertNotIn(key, malformed.text)

            rejected = client.put(route, json={"gemini_api_key": key}, headers={
                **origin, "Origin": "http://untrusted.example"
            })
            self.assertEqual(rejected.status_code, 403)
            self.assertFalse(client.get(route).json()["gemini_api_key"])

            saved = client.put(route, json={"gemini_api_key": key}, headers=origin)
            self.assertEqual(saved.status_code, 200)
            self.assertTrue(saved.json()["saved_keys"]["gemini_api_key"])
            self.assertNotIn(key, saved.text)
            self.assertNotIn(key, client.get(route).text)

            with patch.dict("os.environ", {"GEMINI_API_KEY": "replacement-from-environment"}):
                self.assertEqual(Settings(_env_file=None).gemini_api_key, "replacement-from-environment")
            with patch.dict("os.environ"):
                import os
                os.environ.pop("GEMINI_API_KEY", None)
                self.assertEqual(Settings(_env_file=None).gemini_api_key, key)
                self.addCleanup(get_settings.cache_clear)
                get_settings.cache_clear()
                status = client.get("/api/integrations/status")
                self.assertTrue(status.json()["gemini_configured"])
                self.assertNotIn(key, status.text)

            removed = client.put(route, json={"gemini_api_key": None}, headers=origin)
            self.assertFalse(removed.json()["saved_keys"]["gemini_api_key"])
