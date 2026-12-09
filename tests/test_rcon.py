import json
import os
import shutil
import socket
import struct
import subprocess
import threading
import unittest

from minecraft_agent.resources import resource_path


MODULE_PATH = resource_path("minecraft_agent", "rcon.psm1")


def read_exact(connection, count):
    chunks = []
    remaining = count
    while remaining:
        chunk = connection.recv(remaining)
        if not chunk:
            raise ConnectionError("RCON test peer disconnected")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def read_packet(connection):
    length = struct.unpack("<i", read_exact(connection, 4))[0]
    body = read_exact(connection, length)
    request_id, packet_type = struct.unpack("<ii", body[:8])
    return request_id, packet_type, body[8:-2].decode("utf-8")


def write_packet(connection, request_id, packet_type, payload):
    body = struct.pack("<ii", request_id, packet_type) + payload.encode("utf-8") + b"\0\0"
    connection.sendall(struct.pack("<i", len(body)) + body)


class RconTunnelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.powershell = shutil.which("pwsh") or shutil.which("powershell")

    def run_powershell(self, script, environment):
        if not self.powershell:
            self.skipTest("PowerShell is not installed")
        env = os.environ.copy()
        env.update(environment)
        env["MINECRAFT_RCON_MODULE"] = str(MODULE_PATH)
        return subprocess.run(
            [
                self.powershell,
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                script,
            ],
            capture_output=True,
            text=True,
            env=env,
            timeout=15,
            check=False,
        )

    def test_tunnel_arguments_bind_both_ends_to_loopback(self):
        script = (
            "Import-Module $env:MINECRAFT_RCON_MODULE -Force; "
            "$tunnelArgs = @(Get-RconTunnelArguments -LocalPort 51234 "
            "-RemotePort 25575 -SshAlias 'ftb'); "
            "ConvertTo-Json -InputObject $tunnelArgs -Compress"
        )
        result = self.run_powershell(script, {})
        self.assertEqual(result.returncode, 0, result.stderr)
        arguments = json.loads(result.stdout)
        self.assertIn("127.0.0.1:51234:127.0.0.1:25575", arguments)
        self.assertEqual(arguments[-1], "ftb")
        self.assertIn("BatchMode=yes", arguments)
        self.assertIn("ExitOnForwardFailure=yes", arguments)

        rejected = self.run_powershell(
            (
                "Import-Module $env:MINECRAFT_RCON_MODULE -Force; "
                "Get-RconTunnelArguments -LocalPort 51234 -RemotePort 65536 "
                "-SshAlias 'ftb'"
            ),
            {},
        )
        self.assertNotEqual(rejected.returncode, 0)

    def test_generic_rcon_commands_are_rejected_before_tunnel_factory(self):
        script = (
            "Import-Module $env:MINECRAFT_RCON_MODULE -Force; "
            "$result = Invoke-RconCommand -Command 'whitelist add Alice;op' "
            "-TunnelFactory { throw 'tunnel must not start' }; "
            "$result | ConvertTo-Json -Compress"
        )
        result = self.run_powershell(
            script,
            {
                "MINECRAFT_SSH_ALIAS": "test-alias",
                "MINECRAFT_RCON_PORT": "25575",
                "MINECRAFT_RCON_PASSWORD": "unit-test-not-a-credential",
            },
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        response = json.loads(result.stdout)
        self.assertFalse(response["success"])
        self.assertIn("fixed whitelist commands", response["error"])

    def test_rcon_handshake_and_fixed_list_command_use_mock_tunnel(self):
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        server.settimeout(5)
        port = server.getsockname()[1]
        observed = []
        failures = []

        def serve():
            try:
                connection, _ = server.accept()
                with connection:
                    connection.settimeout(5)
                    auth_id, auth_type, password = read_packet(connection)
                    observed.append((auth_id, auth_type, password))
                    write_packet(connection, auth_id, 2, "")
                    request_id, request_type, command = read_packet(connection)
                    observed.append((request_id, request_type, command))
                    write_packet(
                        connection,
                        request_id,
                        0,
                        "There are 1 whitelisted players: Player_1",
                    )
            except Exception as error:
                failures.append(error)
            finally:
                server.close()

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        fake_secret = "unit-test-not-a-credential"
        script = (
            "Import-Module $env:MINECRAFT_RCON_MODULE -Force; "
            "$result = Invoke-RconCommand -Command 'whitelist list' "
            "-TunnelFactory { @{ process = $null; local_port = [int]$env:MOCK_RCON_PORT } }; "
            "$result | ConvertTo-Json -Compress"
        )
        result = self.run_powershell(
            script,
            {
                "MINECRAFT_SSH_ALIAS": "test-alias",
                "MINECRAFT_RCON_PORT": "25575",
                "MINECRAFT_RCON_PASSWORD": fake_secret,
                "MOCK_RCON_PORT": str(port),
            },
        )
        thread.join(timeout=5)

        self.assertFalse(thread.is_alive())
        self.assertEqual(result.returncode, 0, result.stderr)
        response = json.loads(result.stdout)
        self.assertEqual(failures, [], (response, observed))
        self.assertTrue(response["success"], response)
        self.assertIn("Player_1", response["output"])
        self.assertNotIn(fake_secret, result.stdout)
        self.assertEqual(
            observed,
            [
                (1, 3, fake_secret),
                (2, 2, "whitelist list"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
