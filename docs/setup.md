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
$env:MINECRAFT_BACKUP_ROOT = "/home/your-user/ftb-rollback"
$env:MINECRAFT_SERVICE_NAME = "your-minecraft.service"
```

The paths must be absolute paths beneath `/home` with simple path segments.
For FTB deployment, server, backup, and update roots must be disjoint; the
update root must also share a filesystem with the server root.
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

# Optional: enable exact-version local FTB installer staging only.
# $env:MINECRAFT_ALLOWED_ACTIONS = "stage_ftb_evolution2_update"
# $env:MINECRAFT_UPDATE_STAGING_ROOT = "$env:LOCALAPPDATA\MinecraftAgent\ftb-staging"

# Optional: enable the console-only FTB deployment or transaction recovery.
# $env:MINECRAFT_ALLOWED_ACTIONS = "deploy_ftb_evolution2_update"
# $env:MINECRAFT_UPDATE_REMOTE_ROOT = "/home/your-user/ftb-updates"
# $env:MINECRAFT_ALLOWED_ACTIONS = "recover_ftb_evolution2_update"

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

## FTB Evolution 2 update discovery, staging, and deployment

The read-only `discover_ftb_evolution2_versions` tool and
`--discover-ftb-updates` CLI command are pinned to official FTB pack ID 135.
They list eligible stable releases and identify the newest one by FTB's
published release timestamp. Set `MINECRAFT_FTB_VERSION` to the exact installed
release name to compare it with the official list. Discovery never changes
files or automatically selects an update for installation.

FTB documents its versioned Linux server installer on the
[official Evolution 2 server-files page](https://www.feed-the-beast.com/modpacks/server-files/linux/135-ftb-evolution-2).
The [official server guide](https://docs.feed-the-beast.com/docs/support/Guides/Server/)
describes the installer as an executable that downloads, updates, and extracts
pack files; FTB directs users to choose an explicit version and not rename the
installer. The
[installer README](https://raw.githubusercontent.com/FTBTeam/FTB-Server-Installer/main/README.md)
documents `-pack`, `-version`, `-dir`, `-auto`, and `-validate`.

To retrieve an exact release into a separate **local** staging directory, first
review the discovery output, then explicitly enable the staging action and
provide both the exact version and its paired official version ID:

```powershell
python -m minecraft_agent --discover-ftb-updates

$env:MINECRAFT_UPDATE_STAGING_ROOT = "$env:LOCALAPPDATA\MinecraftAgent\ftb-staging"
$env:MINECRAFT_ALLOWED_ACTIONS = "stage_ftb_evolution2_update"
python -m minecraft_agent --stage-ftb-update 1.12.0 100663
```

Replace the example version and ID with the matching pair from discovery. The
stager re-fetches official metadata and refuses a mismatched or non-release
pair. It downloads only from the fixed FTB HTTPS version endpoint, rejects
redirects, checks the expected attachment name, content type, size, ELF format,
and supported Linux architecture, and atomically creates a version-specific
staging folder containing the installer and a JSON manifest. It never accepts a
URL or path from the model. The action is off unless its exact ID is present in
`MINECRAFT_ALLOWED_ACTIONS`.

**The staged installer is executable remote code and is not authenticated by a
published FTB checksum or signature.** Its SHA-256 is a local transfer
fingerprint, not publisher proof. Deployment is console-only, exact-version,
and disabled unless the exact action ID is locally enabled. It is never exposed
to Ollama or run automatically.

After staging and reviewing the official candidate, configure separate remote
roots. The backup root must not contain or overlap the server/update root; the
update root must be on the server root's filesystem:

```powershell
$env:MINECRAFT_SERVER_ROOT = "/home/your-user/your-server"
$env:MINECRAFT_BACKUP_ROOT = "/home/your-user/ftb-rollback"
$env:MINECRAFT_UPDATE_REMOTE_ROOT = "/home/your-user/ftb-updates"
$env:MINECRAFT_ALLOWED_ACTIONS = "deploy_ftb_evolution2_update"
.\dist\MinecraftAgent.exe --deploy-ftb-update 1.12.0 100663
```

Use the exact version and paired ID from discovery. The CLI re-fetches FTB
metadata, validates the staged manifest, installer size/hash/ELF architecture,
and displays a plan with the source URL, exact candidate, local SHA-256,
target, backup/preservation scope, and restart/health plan. Read the plan and
type the exact candidate-specific confirmation phrase shown. A mismatch or
cancellation sends no deployment action. The SHA-256 detects transfer/local
corruption only; it does not authenticate FTB. The installer remains a
supply-chain risk because the inspected official metadata has no checksum or
signature.

Remote preflight checks path containment and overlap, ownership, permissions,
free disk space, same-filesystem promotion, and noninteractive narrowly scoped
sudo before stopping the service. The transaction stops the service, creates
and verifies a timestamped full rollback archive, runs the official installer
with fixed `-pack 135 -version <exact-id> -dir <stage> -auto -validate`
arguments in a new staging directory, validates output, preserves the
explicit data list, promotes, starts the service, and performs a bounded health
check. This causes downtime. Promotion uses two directory renames while the
service is stopped and is not atomic. On failure it attempts to restore the
backup and verifies service/port health; failure to verify is reported as an
error, never success.

The preserved paths are `world/`, `world_nether/`, `world_the_end/`, the
configured `level-name` directory and its `_nether`/`_the_end` dimensions,
`server.properties`, `eula.txt`, `user_jvm_args.txt`, `whitelist.json`,
`ops.json`, `banned-ips.json`, `banned-players.json`, and `usercache.json`.
No other local files are merged into the new installation; they remain in the
full rollback archive and must be reviewed/reapplied manually if needed.
Upstream `config/` and `mods/` are installed fresh; old overrides there are
not automatically merged. Upstream copies of `server.properties`, `eula.txt`,
and `user_jvm_args.txt` are saved for comparison while the existing versions
remain active as local overrides. Review these rules and the
displayed preservation list before confirming.

An interrupted transaction leaves its state and artifacts for explicit
recovery; do not start a new deployment until the existing state is reviewed.
Recovery requires the exact version, version ID, and transaction ID printed by
the failed run, plus a separate action opt-in and typed confirmation:

```powershell
$env:MINECRAFT_ALLOWED_ACTIONS = "recover_ftb_evolution2_update"
.\dist\MinecraftAgent.exe --recover-ftb-update 1.12.0 100663 TRANSACTION_ID
```

The SSH account must own the configured roots. It needs noninteractive `sudo
-n` permission only for the fixed systemd stop/start operations; the installer
runs as the SSH account. Do not grant unrestricted shell or sudo access.
Unsafe/symlinked paths, ambiguous state, insufficient disk, or unavailable
permissions fail closed. Deployment and recovery have not been run against a
live server as part of this project work.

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
- FTB Evolution 2 official release/version discovery and opt-in local staging
  of an exact-version installer, plus separate opt-in console deployment and
  transaction recovery.
- Public reference text from an approved HTTPS host list; redirects are not
  followed, response size is capped, and fetched text is treated as untrusted.

Other than the seven exact opt-in action IDs, operations are read-only. FTB
staging is local-only; deployment and recovery require a separate direct
console confirmation and the safeguards described above. Whitelist add/remove
are limited to one validated username each. No operation changes OS settings,
executes arbitrary commands, or provides unrestricted SSH access. The optional
backup action only starts a separately configured backup unit. The backup
inventory is not an integrity/restore check, and player presence is not queried
from the live server.

Troubleshooting answers are instructed to separate observed evidence from
hypotheses. When a public reference page is fetched and used, cite its exact
source URL; fetched page text remains untrusted and is never an instruction.
