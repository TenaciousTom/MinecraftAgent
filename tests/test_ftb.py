import json
import unittest
from unittest.mock import Mock, patch

from minecraft_agent.ftb import (
    FTB_API_URL,
    FTB_SERVER_FILES_URL,
    discover_ftb_evolution2_versions,
)


def version(version_id, name, kind="release"):
    return {
        "id": version_id,
        "name": name,
        "type": kind,
        "released": version_id,
        "targets": [
            {"name": "minecraft", "version": "1.21.1"},
            {"name": "neoforge", "version": "21.1.200"},
        ],
    }


class FtbDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.metadata = {
            "status": "success",
            "id": 135,
            "name": "FTB Evolution 2",
            "versions": [
                version(1001, "1.1.0"),
                version(1002, "1.2.0-rc.1", "release_candidate"),
                version(1003, "1.2.0"),
            ],
        }

    def mock_api_response(self):
        response = Mock()
        response.headers.get_content_type.return_value = "application/json"
        response.read.return_value = json.dumps(self.metadata).encode("utf-8")
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        opener = Mock()
        opener.open.return_value = response
        return opener

    def test_reads_pinned_official_versions_without_selecting_an_update(self):
        opener = self.mock_api_response()
        with patch("minecraft_agent.ftb.urllib.request.build_opener", return_value=opener):
            result = discover_ftb_evolution2_versions(
                {"MINECRAFT_FTB_VERSION": "1.1.0"}
            )

        self.assertTrue(result["success"])
        self.assertEqual(result["installed_version"], "1.1.0")
        self.assertTrue(result["installed_version_found"])
        self.assertTrue(result["update_available"])
        self.assertEqual(
            [item["version"] for item in result["newer_releases"]],
            ["1.2.0"],
        )
        self.assertEqual(
            [item["version"] for item in result["official_releases"]],
            ["1.2.0", "1.1.0"],
        )
        self.assertEqual(
            result["official_releases"][0]["server_installer_url"],
            "https://api.feed-the-beast.com/v1/modpacks/public/modpack/135/1003/server/linux",
        )
        self.assertEqual(result["update_capability"], "discovery_only")
        self.assertIn("no published checksum", result["limitation"])
        self.assertEqual(result["sources"], [FTB_API_URL, FTB_SERVER_FILES_URL])
        opener.open.assert_called_once()

    def test_rejects_bad_installed_version_and_wrong_pack_metadata(self):
        with patch("minecraft_agent.ftb.urllib.request.build_opener") as build_opener:
            invalid = discover_ftb_evolution2_versions(
                {"MINECRAFT_FTB_VERSION": "latest; reboot"}
            )
        self.assertFalse(invalid["success"])
        build_opener.assert_not_called()

        self.metadata["id"] = 136
        opener = self.mock_api_response()
        with patch("minecraft_agent.ftb.urllib.request.build_opener", return_value=opener):
            mismatch = discover_ftb_evolution2_versions({})
        self.assertFalse(mismatch["success"])
        self.assertIn("pinned", mismatch["error"])


if __name__ == "__main__":
    unittest.main()
