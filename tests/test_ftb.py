import hashlib
import json
import tempfile
import unittest
from email.message import Message
from pathlib import Path
from unittest.mock import Mock, patch

from minecraft_agent.ftb import (
    FTB_API_URL,
    FTB_SERVER_FILES_URL,
    discover_ftb_evolution2_versions,
    stage_ftb_evolution2_update,
)


def version(version_id, name, kind="release"):
    return {
        "id": version_id,
        "name": name,
        "type": kind,
        "private": False,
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
        self.assertEqual(result["latest_stable"]["version"], "1.2.0")
        self.assertEqual(result["latest_stable"]["version_id"], 1003)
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
        self.assertEqual(result["update_capability"], "approval_gated_deployment")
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

    def installer_bytes(self, machine=62):
        body = bytearray(64)
        body[:4] = b"\x7fELF"
        body[4] = 2
        body[5] = 1
        body[18:20] = machine.to_bytes(2, "little")
        return bytes(body)

    def metadata_response(self):
        response = Mock()
        response.headers.get_content_type.return_value = "application/json"
        response.read.return_value = json.dumps(self.metadata).encode("utf-8")
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        return response

    def installer_response(self, body, *, filename="serverinstall_135_1003", url=None):
        headers = Message()
        headers["Content-Type"] = "application/octet-stream"
        headers["Content-Disposition"] = f'attachment; filename="{filename}"'
        headers["Content-Length"] = str(len(body))
        response = Mock()
        response.headers = headers
        response.geturl.return_value = (
            "https://api.feed-the-beast.com/v1/modpacks/public/modpack/135/1003/server/linux"
            if url is None
            else url
        )
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        remaining = body

        def read(size):
            nonlocal remaining
            chunk, remaining = remaining[:size], remaining[size:]
            return chunk

        response.read.side_effect = read
        return response

    def test_exact_official_version_is_downloaded_to_atomic_non_executable_stage(self):
        body = self.installer_bytes()
        api_response = self.metadata_response()
        installer_response = self.installer_response(body)
        api_opener = Mock()
        api_opener.open.return_value = api_response
        installer_opener = Mock()
        installer_opener.open.return_value = installer_response
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "staging"
            with patch(
                "minecraft_agent.ftb.urllib.request.build_opener",
                side_effect=[api_opener, installer_opener],
            ):
                result = stage_ftb_evolution2_update(
                    "1.2.0",
                    1003,
                    {"MINECRAFT_UPDATE_STAGING_ROOT": str(root)},
                )

            self.assertTrue(result["success"], result)
            self.assertEqual(result["state"], "staged_only")
            self.assertFalse(result["installer_executed"])
            self.assertFalse(result["live_server_modified"])
            self.assertEqual(result["installer_sha256"], hashlib.sha256(body).hexdigest())
            version_dir = root / "ftb-evolution-2" / "1003"
            staged_file = version_dir / "serverinstall_135_1003.staged"
            self.assertEqual(staged_file.read_bytes(), body)
            manifest = json.loads((version_dir / "manifest.json").read_text("utf-8"))
            self.assertEqual(manifest["version"], "1.2.0")
            self.assertEqual(manifest["version_id"], 1003)
            self.assertEqual(manifest["installer_sha256"], hashlib.sha256(body).hexdigest())
            self.assertFalse(manifest["official_checksum_available"])
            self.assertFalse(manifest["installer_executed"])
            self.assertFalse(any(path.name.startswith(".1003-") for path in version_dir.parent.iterdir()))
            api_opener.open.assert_called_once()
            installer_opener.open.assert_called_once()

    def test_staging_rejects_unpaired_versions_and_bad_installer_responses(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "staging"
            api_response = self.metadata_response()
            api_opener = Mock()
            api_opener.open.return_value = api_response
            unpaired_opener = Mock()
            with patch(
                "minecraft_agent.ftb.urllib.request.build_opener",
                return_value=api_opener,
            ):
                mismatch = stage_ftb_evolution2_update(
                    "1.1.0", 1003, {"MINECRAFT_UPDATE_STAGING_ROOT": str(root)}
                )
            self.assertFalse(mismatch["success"])
            self.assertIn("exact version and ID", mismatch["error"])
            self.assertFalse(root.exists())

            api_opener = Mock()
            api_opener.open.return_value = self.metadata_response()
            bad_installer = self.installer_response(
                self.installer_bytes(), filename="serverinstall_135_1002"
            )
            installer_opener = Mock()
            installer_opener.open.return_value = bad_installer
            with patch(
                "minecraft_agent.ftb.urllib.request.build_opener",
                side_effect=[api_opener, installer_opener],
            ):
                invalid = stage_ftb_evolution2_update(
                    "1.2.0", 1003, {"MINECRAFT_UPDATE_STAGING_ROOT": str(root)}
                )
            self.assertFalse(invalid["success"])
            self.assertIn("filename", invalid["error"])
            self.assertEqual(list((root / "ftb-evolution-2").iterdir()), [])

    def test_staging_rejects_non_elf_or_unknown_architecture(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "staging"
            for body in (b"not an executable", self.installer_bytes(machine=3)):
                with self.subTest(body=body[:10]):
                    api_opener = Mock()
                    api_opener.open.return_value = self.metadata_response()
                    installer_opener = Mock()
                    installer_opener.open.return_value = self.installer_response(body)
                    with patch(
                        "minecraft_agent.ftb.urllib.request.build_opener",
                        side_effect=[api_opener, installer_opener],
                    ):
                        result = stage_ftb_evolution2_update(
                            "1.2.0",
                            1003,
                            {"MINECRAFT_UPDATE_STAGING_ROOT": str(root)},
                        )
                    self.assertFalse(result["success"])
                    self.assertFalse((root / "ftb-evolution-2" / "1003").exists())

    def test_staging_rejects_unpinned_url_content_type_and_oversize(self):
        body = self.installer_bytes()
        cases = (
            (self.installer_response(body, url="https://attacker.example/file"), None),
            (self.installer_response(body), "text/html"),
            (self.installer_response(body), "oversize"),
        )
        for installer_response, content_type in cases:
            with self.subTest(content_type=content_type, url=installer_response.geturl()):
                if content_type and content_type != "oversize":
                    installer_response.headers.replace_header(
                        "Content-Type", content_type
                    )
                with tempfile.TemporaryDirectory() as directory:
                    root = Path(directory) / "staging"
                    api_opener = Mock()
                    api_opener.open.return_value = self.metadata_response()
                    installer_opener = Mock()
                    installer_opener.open.return_value = installer_response
                    with patch(
                        "minecraft_agent.ftb.urllib.request.build_opener",
                        side_effect=[api_opener, installer_opener],
                    ), patch(
                        "minecraft_agent.ftb._MAX_INSTALLER_BYTES",
                        10 if content_type == "oversize" else 128_000_000,
                    ):
                        result = stage_ftb_evolution2_update(
                            "1.2.0",
                            1003,
                            {"MINECRAFT_UPDATE_STAGING_ROOT": str(root)},
                        )
                    self.assertFalse(result["success"])
                    self.assertFalse(
                        (root / "ftb-evolution-2" / "1003").exists()
                    )

    def test_staging_root_must_be_absolute_and_outside_repository(self):
        for root in ("relative/stage", str(Path(__file__).resolve().parents[1])):
            with self.subTest(root=root), patch(
                "minecraft_agent.ftb.urllib.request.build_opener"
            ) as build_opener:
                result = stage_ftb_evolution2_update(
                    "1.2.0",
                    1003,
                    {"MINECRAFT_UPDATE_STAGING_ROOT": root},
                )
            self.assertFalse(result["success"])
            self.assertIn("staging", result["error"].lower())
            build_opener.assert_not_called()


if __name__ == "__main__":
    unittest.main()
