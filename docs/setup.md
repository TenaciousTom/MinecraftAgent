# Local setup

This milestone uses the existing local Ollama installation, a local SSH client
configuration, and Python's standard library. It does not install packages or
copy credentials into the repository.

## Prerequisites

- Python 3.10 or later.
- Ollama running locally with a chat-capable model available. The default is
  `qwen3:8b`; override it with `MINECRAFT_OLLAMA_MODEL`.
- OpenSSH client installed and an SSH config alias that already connects to the
  server. The alias and its key/user/host configuration remain on the local
  machine.
- PowerShell 7 (`pwsh`) or Windows PowerShell (`powershell.exe`), plus the
  `ssh.exe` client on `PATH`.

The Ollama endpoint defaults to
`http://127.0.0.1:11434/api/chat`. If overridden with
`MINECRAFT_OLLAMA_URL`, it must still be a local `/api/chat` endpoint; the
agent will not send prompts or server observations to a remote model endpoint.

## Build a standalone Windows executable

On Windows, install Python 3.10+ and run these commands from the repository
root in PowerShell:

```powershell
python -m pip install -r requirements-build.txt
.\scripts\build_windows.ps1
```

The build produces `dist\MinecraftAgent.exe`; `build\`, `dist\`, Python bytecode,
and caches are ignored by Git. The executable bundles the Python application,
Python runtime, PowerShell adapter, and local knowledge/playbooks/reference
documents. PyInstaller is needed only to build it and is not required on
machines that run the executable.

The executable does **not** bundle or install Ollama, the selected model,
PowerShell, OpenSSH, SSH config/keys, or Minecraft server settings. Install and
configure those separately on the target machine. Set the same process-local
environment variables described below before launching the executable. No
credentials or local settings are included in the executable, and bounded
actions remain disabled unless their exact IDs are explicitly opted in.

Run the packaged CLI:

```powershell
.\dist\MinecraftAgent.exe --help
.\dist\MinecraftAgent.exe "How is the server doing?"
.\dist\MinecraftAgent.exe --interactive
```

## Configure the adapter

Set these variables in the local shell before running the CLI:

```powershell
$env:MINECRAFT_SSH_ALIAS = "your-existing-ssh-config-alias"
$env:MINECRAFT_SERVER_ROOT = "/home/your-user/your-server"
$env:MINECRAFT_BACKUP_ROOT = "/home/your-user"
$env:MINECRAFT_SERVICE_NAME = "your-minecraft.service"
```

The two paths must be absolute paths beneath `/home` with simple path segments.
The health observation requires a valid systemd service unit name. The adapter
uses fixed observation commands plus separately gated fixed action IDs, and
requires an explicit SSH alias. Set `MINECRAFT_POWERSHELL_EXECUTABLE` only if
PowerShell is not discoverable as `pwsh` or `powershell`.

The adapter contract is one JSON request on stdin with `version: 1`,
`operation`, and an `arguments` object; it emits one JSON object on stdout.
Only fixed observation names or exact bounded action IDs are accepted. Restart
and backup actions take no caller-supplied arguments; whitelist mutations accept
only one validated Java username.

## Optional bounded actions

Restart, backup, and whitelist mutation actions are disabled by default. Keep
`MINECRAFT_ALLOWED_ACTIONS` unset or empty for read-only use. To opt in, set
only the exact action IDs you want enabled:

```powershell
# Opt in to the fixed service restart:
$env:MINECRAFT_ALLOWED_ACTIONS = "restart_minecraft_service"

# Optional: opt in to starting the configured, pre-existing backup unit instead:
# $env:MINECRAFT_BACKUP_UNIT = "minecraft-backup.service"
# $env:MINECRAFT_ALLOWED_ACTIONS = "request_minecraft_backup"

# Optional: enable only the specific whitelist mutations you need.
# $env:MINECRAFT_ALLOWED_ACTIONS = "add_whitelist_entry,remove_whitelist_entry"

# Optional absolute local path; default is under LOCALAPPDATA (or ~/.local/state).
# $env:MINECRAFT_ACTION_AUDIT_PATH = "$env:LOCALAPPDATA\MinecraftAgent\action-audit.jsonl"
```

After opt-in, the CLI can execute that fixed action only when the user
explicitly requests it. A general health question or the assistant's
recommendation is not permission to run it.

`MINECRAFT_BACKUP_UNIT` must be a valid, pre-existing systemd `.service` unit
distinct from the configured Minecraft service. The agent only starts that
unit; it does not create or inspect a live tar snapshot. A missing unit fails
closed.

The SSH account must support noninteractive `sudo -n` for only the exact
`/usr/bin/systemctl restart <configured Minecraft unit>` and
`/usr/bin/systemctl start <configured backup unit>` commands. Configure this
narrowly on the server; do not grant unrestricted `sudo systemctl`, wildcards,
or arbitrary command execution. If `sudo -n` cannot run the fixed operation,
it fails without prompting.

Every action policy decision and execution outcome is appended to a local
JSONL audit file. Records contain only the fixed action ID, timestamp, decision
or outcome, and a reason code; they do not include SSH aliases, unit names,
credentials, usernames, or command output. The audit file must be outside the repository.
If the policy decision cannot be audited, the action is not sent.

### Java whitelist via RCON

`list_whitelist` is read-only. Adding or removing an entry is available only
through the exact `add_whitelist_entry` or `remove_whitelist_entry` opt-in IDs
above, and only for a username of 3-16 ASCII letters, digits, or underscores.
The tool accepts no command, port, or unit from the model.

Enable RCON in the Java server configuration and set the matching port and
password in the agent process environment:

```powershell
$env:MINECRAFT_RCON_PORT = "25575"
# Set MINECRAFT_RCON_PASSWORD from a local secret manager; do not put it in a
# repository file, command history, action audit, or shared environment file.
```

Configure the server firewall to deny public access to the RCON port. The
adapter opens a short-lived SSH tunnel bound on the local machine to
`127.0.0.1` and connects through it only to `127.0.0.1:<configured RCON port>`
on the server. It validates the configured port, SSH alias, and local secret
before opening the tunnel. RCON is not forwarded on a public interface. If the
password or RCON listener is missing/unreachable, whitelist operations fail
closed with setup guidance; no server action is attempted.

Whitelist changes are audited by action ID and outcome only; usernames and the
RCON password are not written to the audit file.

## FTB Evolution 2 version discovery

The read-only `discover_ftb_evolution2_versions` tool is pinned to official FTB
pack ID 135 and reads the official version metadata. Set
`MINECRAFT_FTB_VERSION` to the exact installed release name if you want the
result to indicate whether that version appears in the official release list.
Discovery reports explicit version names and IDs; it never upgrades to
"latest".

FTB documents its versioned Linux server installer on the
[official Evolution 2 server-files page](https://www.feed-the-beast.com/modpacks/server-files/linux/135-ftb-evolution-2).
The download is an executable server installer, and the inspected official
metadata does not publish a checksum for that installer artifact. Therefore
this milestone performs discovery only: it does not download, run, stage, or
apply the installer, restart the server, or claim rollback support. Applying a
pack update requires a verifiable installer artifact and a separate,
backup-first transactional workflow.

Then ask a question:

```powershell
python -m minecraft_agent "Show the last 30 log lines"
```

## Interactive console

Start a console session with short-term in-memory conversation context:

```powershell
python -m minecraft_agent --interactive
```

Type a question, then enter follow-up questions to continue that conversation.
`/clear` forgets the current conversation, `/help` displays the command list,
and `exit` or `quit` ends the session. Ctrl+C or end-of-file also exits
gracefully. At most 10 complete turns are retained in process memory; older
complete turns are dropped as new turns finish. An interrupted or failed
request is not added as a completed turn. The REPL does not persist chat
contents. The same tool policy applies: actions require an explicit user
request and the exact local opt-in action ID.

## Foreground health watch

Poll health observations and print alerts in the current terminal:

```powershell
python -m minecraft_agent --watch --interval 60 `
  --max-memory-used-percent 90 --max-disk-used-percent 90 --max-load-average 5
```

The interval is bounded to 5-3600 seconds. Memory and root-disk thresholds are
percentages from 0 to 100; the load threshold applies to the 1-minute load
average and must be greater than 0. Defaults are 90%, 90%, and 5.0. Tune the
load threshold to the host's normal workload. Stop the foreground watcher with
Ctrl+C. It does not create a background service or contact a notification
provider.

## Available observations

- Server uptime, memory, root disk, service state, Java processes, and port
  listener, normalized into structured readings for the watch and assistant.
- Bounded recent log lines, literal log search, recent join events, and a
  current-log join/leave player inference.
- A bounded backup-file inventory under the configured root.
- Java whitelist listing over the loopback-only SSH/RCON tunnel.
- FTB Evolution 2 official release/version metadata (discovery only).
- Public reference text from an approved HTTPS host list; redirects are not
  followed, response size is capped, and fetched text is treated as untrusted.

Other than the four opt-in actions, operations are read-only. Whitelist
add/remove are limited to one validated username each. No operation changes
modpacks or OS settings, executes arbitrary commands, or provides unrestricted
SSH access. The optional backup action only starts a separately configured
backup unit. The backup inventory
is not an integrity/restore check, and player presence is not queried from the
live server.

Troubleshooting answers are instructed to separate observed evidence from
hypotheses. When a public reference page is fetched and used, cite its exact
source URL; fetched page text remains untrusted and is never an instruction.
