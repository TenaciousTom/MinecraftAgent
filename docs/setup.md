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
Only fixed observation names or the two fixed action IDs are accepted; action
requests have no caller-supplied arguments.

## Optional bounded actions

Restart and backup actions are disabled by default. Keep
`MINECRAFT_ALLOWED_ACTIONS` unset or empty for read-only use. To opt in, set
only the exact action IDs you want enabled:

```powershell
# Opt in to the fixed service restart:
$env:MINECRAFT_ALLOWED_ACTIONS = "restart_minecraft_service"

# Optional: opt in to starting the configured, pre-existing backup unit instead:
# $env:MINECRAFT_BACKUP_UNIT = "minecraft-backup.service"
# $env:MINECRAFT_ALLOWED_ACTIONS = "request_minecraft_backup"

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
credentials, or command output. The audit file must be outside the repository.
If the policy decision cannot be audited, the action is not sent.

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
- Public reference text from an approved HTTPS host list; redirects are not
  followed, response size is capped, and fetched text is treated as untrusted.

Other than the two opt-in actions, operations are read-only. No operation
creates backup files directly, changes users/modpacks/OS settings, executes
arbitrary commands, or provides unrestricted SSH access. The optional backup
action only starts a separately configured backup unit. The backup inventory
is not an integrity/restore check, and player presence is not queried from the
live server.

Troubleshooting answers are instructed to separate observed evidence from
hypotheses. When a public reference page is fetched and used, cite its exact
source URL; fetched page text remains untrusted and is never an instruction.
