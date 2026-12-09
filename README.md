# MinecraftAgent

A local Minecraft server assistant. Python owns the CLI, local Ollama
conversation, tool policy, and public-reference fetching. Remote observations
are delegated through a narrowly scoped PowerShell adapter that accepts and
returns JSON; it does not accept arbitrary shell commands.

## Windows standalone build

From a Windows PowerShell prompt, install the build-only dependency and create
a single-file executable:

```powershell
python -m pip install -r requirements-build.txt
.\scripts\build_windows.ps1
```

The executable is written to `dist\MinecraftAgent.exe`. See
[the setup guide](docs/setup.md) for runtime prerequisites and usage.

## Setup

See [the setup guide](docs/setup.md) for Python, local Ollama, and SSH
prerequisites. No hostnames, SSH aliases, credentials, or server paths are
stored in this repository.

## Run

```powershell
python -m minecraft_agent "How is the server doing?"
```

Read-only health, logs, player-log inference, backup inventory, whitelist
listing, and official FTB Evolution 2 version discovery are available. The
inferred player roster comes from log events, not a live query; backup inventory
does not verify backup integrity.

Five bounded action tools (restart, backup request, whitelist add/remove, and
exact-version FTB installer staging)
are disabled unless their exact action IDs are explicitly enabled in local
configuration. See the setup guide for their prerequisites and local audit
log. No arbitrary commands or paths are accepted. FTB staging downloads the
official exact-version installer to a separate local folder but never executes
or deploys it; the installer has no published checksum/signature and no
automated apply/rollback path is enabled.

Run the focused tests with:

```powershell
python -m unittest discover -s tests
```

Run a foreground health watch (Ctrl+C to stop):

```powershell
python -m minecraft_agent --watch --interval 60 `
  --max-memory-used-percent 90 --max-disk-used-percent 90 --max-load-average 5
```

The watch only prints console alerts; it does not install a service or send
notifications. Health readings that are missing or malformed are identified
instead of being treated as healthy or estimated.

Start the console REPL with bounded, in-memory conversation history:

```powershell
python -m minecraft_agent --interactive
```

In the REPL, enter a question or follow-up, `/clear` to reset conversation
history, `/help` to list commands, or `exit`/`quit` to leave. EOF and Ctrl+C
also exit gracefully. Chat contents stay in process memory and are not saved.
