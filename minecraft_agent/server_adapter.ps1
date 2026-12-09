$ErrorActionPreference = "Stop"
[Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Import-Module (Join-Path $PSScriptRoot "rcon.psm1") -Force

function Get-ObjectProperty {
    param([object]$Object, [string]$Name)
    $Property = $Object.PSObject.Properties[$Name]
    if ($null -eq $Property) {
        return $null
    }
    return $Property.Value
}

function Get-PosixQuotedArgument {
    param([string]$Value)
    return "'" + $Value.Replace("'", "'\''") + "'"
}

function Test-RemotePath {
    param([string]$Value)
    return $Value -match '^/home(?:/[A-Za-z0-9._-]+)+$' -and
        $Value -notmatch '(^|/)\.{1,2}(/|$)'
}

function Invoke-RemoteFixedCommand {
    param([string]$Command)
    if (-not (Get-Command ssh.exe -ErrorAction SilentlyContinue)) {
        return @{
            success = $false
            exit_code = 127
            output = "OpenSSH client ssh.exe was not found on PATH. Install the Windows OpenSSH Client."
        }
    }
    $Output = & ssh.exe $script:SshAlias $Command 2>&1
    $ExitCode = $LASTEXITCODE
    $Text = (@($Output | ForEach-Object { [string]$_ }) -join "`n")
    return @{
        success = ($ExitCode -eq 0)
        exit_code = $ExitCode
        output = $Text
    }
}

function Invoke-RemoteEncodedFixedCommand {
    param([string]$Command)
    $Command = $Command.Replace("`r`n", "`n").Replace("`r", "`n")
    $EncodedCommand = [Convert]::ToBase64String(
        [System.Text.Encoding]::UTF8.GetBytes($Command)
    )
    return Invoke-RemoteFixedCommand -Command "printf %s $EncodedCommand | base64 -d | sh"
}

function Get-Whitelist {
    $Result = Invoke-RconCommand "whitelist list"
    if (-not $Result.success) {
        return $Result
    }
    return @{
        success = $true
        source = "Minecraft Java whitelist via loopback-only SSH/RCON"
        output = $Result.output
    }
}

function Get-ServerHealth {
    $Command = @'
awk '{printf "uptime_seconds=%.0f\n", $1}' /proc/uptime
awk '{printf "load_average=%s,%s,%s\n", $1, $2, $3}' /proc/loadavg
awk '/^MemTotal:/ {total=$2*1024} /^MemAvailable:/ {available=$2*1024} END {printf "memory_total_bytes=%.0f\nmemory_available_bytes=%.0f\n", total, available}' /proc/meminfo
awk '/^SwapTotal:/ {total=$2*1024} /^SwapFree:/ {free=$2*1024} END {printf "swap_total_bytes=%.0f\nswap_free_bytes=%.0f\n", total, free}' /proc/meminfo
df -B1 --output=size,used,pcent / | awk 'NR==2 {gsub(/%/, "", $3); printf "root_disk_total_bytes=%s\nroot_disk_used_bytes=%s\nroot_disk_used_percent=%s\n", $1, $2, $3}'
printf 'service_state='; systemctl is-active __SERVICE__ 2>/dev/null || true
if command -v pgrep >/dev/null 2>&1; then JavaCount=$(pgrep -fc '[j]ava' 2>/dev/null || true); printf 'java_process_count=%s\n' "${JavaCount:-0}"; else printf 'java_process_count=unknown\n'; fi
if command -v ss >/dev/null 2>&1; then ss -H -ltn 'sport = :25565' 2>/dev/null | awk 'END {printf "minecraft_port_listening=%s\n", (NR > 0 ? "true" : "false")}'; else printf 'minecraft_port_listening=unknown\n'; fi
'@
    $Command = $Command.Replace("__SERVICE__", $script:ServiceName)
    return Invoke-RemoteEncodedFixedCommand -Command $Command
}

function Test-SystemdServiceUnit {
    param([string]$Value)
    return $Value -cmatch '\A[A-Za-z0-9][A-Za-z0-9_.@:-]*\.service\z'
}

function Get-ActionPolicyError {
    param([string]$ActionId)
    $KnownActionIds = @(
        "restart_minecraft_service",
        "request_minecraft_backup",
        "add_whitelist_entry",
        "remove_whitelist_entry"
    )
    if ($KnownActionIds -cnotcontains $ActionId) {
        return "Unknown action is not permitted."
    }

    $Configured = $env:MINECRAFT_ALLOWED_ACTIONS
    if ([string]::IsNullOrWhiteSpace($Configured)) {
        return "Action '$ActionId' is disabled; opt in by listing this exact ID in MINECRAFT_ALLOWED_ACTIONS."
    }
    $ConfiguredIds = @()
    foreach ($ConfiguredId in $Configured.Split(",")) {
        $ConfiguredId = $ConfiguredId.Trim()
        if ([string]::IsNullOrWhiteSpace($ConfiguredId) -or
            $KnownActionIds -cnotcontains $ConfiguredId -or
            $ConfiguredIds -ccontains $ConfiguredId) {
            return "MINECRAFT_ALLOWED_ACTIONS is invalid; no actions are enabled."
        }
        $ConfiguredIds += $ConfiguredId
    }
    if ($ConfiguredIds -cnotcontains $ActionId) {
        return "Action '$ActionId' is disabled; opt in by listing this exact ID in MINECRAFT_ALLOWED_ACTIONS."
    }

    if ($ActionId -in @("restart_minecraft_service", "request_minecraft_backup")) {
        $script:ServiceName = $env:MINECRAFT_SERVICE_NAME
        if (-not (Test-SystemdServiceUnit $script:ServiceName)) {
            return "MINECRAFT_SERVICE_NAME must be a valid systemd .service unit name."
        }
    }
    if ($ActionId -eq "request_minecraft_backup") {
        $script:BackupUnit = $env:MINECRAFT_BACKUP_UNIT
        if (-not (Test-SystemdServiceUnit $script:BackupUnit)) {
            return "MINECRAFT_BACKUP_UNIT must name a valid pre-existing systemd .service unit."
        }
        if ($script:BackupUnit -ceq $script:ServiceName) {
            return "MINECRAFT_BACKUP_UNIT must be distinct from MINECRAFT_SERVICE_NAME."
        }
    }
    if ($ActionId -in @("add_whitelist_entry", "remove_whitelist_entry")) {
        return Get-RconConfigurationError
    }
    return $null
}

function Invoke-BoundedAction {
    param([string]$ActionId, [object]$Arguments)
    $ArgumentNames = @(
        $Arguments.PSObject.Properties |
            Where-Object { $_.MemberType -eq "NoteProperty" } |
            ForEach-Object { $_.Name }
    )
    $IsWhitelistAction = $ActionId -in @("add_whitelist_entry", "remove_whitelist_entry")
    if (($IsWhitelistAction -and
            ($ArgumentNames.Count -ne 1 -or $ArgumentNames[0] -cne "username")) -or
        (-not $IsWhitelistAction -and $ArgumentNames.Count -gt 0)) {
        return @{ success = $false; action_id = $ActionId; error = "Bounded actions do not accept arguments." }
    }
    if ($IsWhitelistAction) {
        $Username = Get-ObjectProperty $Arguments "username"
        if ($Username -isnot [string] -or $Username -cnotmatch '\A[A-Za-z0-9_]{3,16}\z') {
            return @{
                success = $false
                action_id = $ActionId
                error = "username must contain 3 to 16 ASCII letters, digits, or underscores."
            }
        }
    }
    $PolicyError = Get-ActionPolicyError $ActionId
    if ($PolicyError) {
        return @{ success = $false; action_id = $ActionId; error = $PolicyError }
    }
    $script:SshAlias = $env:MINECRAFT_SSH_ALIAS
    if ([string]::IsNullOrWhiteSpace($script:SshAlias) -or
        $script:SshAlias -notmatch '\A[A-Za-z0-9][A-Za-z0-9_.-]*\z') {
        return @{ success = $false; action_id = $ActionId; error = "Set MINECRAFT_SSH_ALIAS to a valid SSH config alias." }
    }

    if ($ActionId -eq "restart_minecraft_service") {
        $QuotedService = Get-PosixQuotedArgument $script:ServiceName
        $Command = @'
if sudo -n /usr/bin/systemctl restart __SERVICE__; then
    ServiceState=$(/usr/bin/systemctl is-active __SERVICE__ 2>/dev/null || true)
    printf 'service_state=%s\n' "$ServiceState"
    if [ "$ServiceState" = active ]; then printf 'action_success=true\n'; else printf 'action_success=false\n'; exit 21; fi
else
    Status=$?
    printf 'action_success=false\n'
    exit "$Status"
fi
'@
        $Command = $Command.Replace("__SERVICE__", $QuotedService)
    } elseif ($ActionId -eq "request_minecraft_backup") {
        $QuotedBackupUnit = Get-PosixQuotedArgument $script:BackupUnit
        $Command = @'
if ! /usr/bin/systemctl cat __BACKUP_UNIT__ >/dev/null 2>&1; then
    printf 'backup_unit_state=missing\naction_success=false\n'
    exit 24
fi
if sudo -n /usr/bin/systemctl start __BACKUP_UNIT__; then
    UnitResult=$(/usr/bin/systemctl show --property=Result --value __BACKUP_UNIT__ 2>/dev/null || true)
    ExecStatus=$(/usr/bin/systemctl show --property=ExecMainStatus --value __BACKUP_UNIT__ 2>/dev/null || true)
    ActiveState=$(/usr/bin/systemctl show --property=ActiveState --value __BACKUP_UNIT__ 2>/dev/null || true)
    printf 'backup_unit_result=%s\nbackup_unit_exec_status=%s\nbackup_unit_active_state=%s\n' "$UnitResult" "$ExecStatus" "$ActiveState"
    if [ "$UnitResult" = success ] && [ "$ExecStatus" = 0 ]; then printf 'action_success=true\n'; else printf 'action_success=false\n'; exit 25; fi
else
    Status=$?
    printf 'action_success=false\n'
    exit "$Status"
fi
'@
        $Command = $Command.Replace("__BACKUP_UNIT__", $QuotedBackupUnit)
    } else {
        $Verb = if ($ActionId -eq "add_whitelist_entry") { "add" } else { "remove" }
        $RconResult = Invoke-RconCommand "whitelist $Verb $Username"
        if (-not $RconResult.success) {
            return @{
                success = $false
                action_id = $ActionId
                error = $RconResult.error
            }
        }
        $Whitelist = Get-Whitelist
        if (-not $Whitelist.success) {
            return @{
                success = $false
                action_id = $ActionId
                error = "RCON accepted the whitelist command, but the resulting whitelist could not be verified."
            }
        }
        $WhitelistText = [string]$Whitelist.output
        $NoPlayers = $WhitelistText -cmatch '\AThere are no whitelisted players\.?\z'
        $ListMatch = [regex]::Match(
            $WhitelistText,
            '\AThere are [0-9]+ whitelisted players?:\s*(.*?)\z',
            [System.Text.RegularExpressions.RegexOptions]::IgnoreCase
        )
        if (-not $NoPlayers -and -not $ListMatch.Success) {
            return @{
                success = $false
                action_id = $ActionId
                error = "RCON accepted the whitelist command, but the whitelist response format was not recognized."
            }
        }
        $ListedNames = @()
        if ($ListMatch.Success -and -not [string]::IsNullOrWhiteSpace($ListMatch.Groups[1].Value)) {
            $ListedNames = @(
                $ListMatch.Groups[1].Value -split "," |
                    ForEach-Object { $_.Trim() } |
                    Where-Object { -not [string]::IsNullOrWhiteSpace($_) }
            )
        }
        $IsPresent = $ListedNames -contains $Username
        $DesiredPresence = $ActionId -eq "add_whitelist_entry"
        if ($IsPresent -ne $DesiredPresence) {
            return @{
                success = $false
                action_id = $ActionId
                error = "The whitelist command returned, but the requested username state was not confirmed."
            }
        }
        return @{
            success = $true
            action_id = $ActionId
            output = $RconResult.output
            verified_username = $Username
            whitelisted = $IsPresent
        }
    }

    $Result = Invoke-RemoteFixedCommand -Command $Command
    $ActionSucceeded = $Result.success -and $Result.output -match '(?m)^action_success=true$'
    $Response = @{
        success = [bool]$ActionSucceeded
        action_id = $ActionId
        output = $Result.output
    }
    if (-not $ActionSucceeded) {
        if ($Result.output -match '(?m)^backup_unit_state=missing$') {
            $Response.error = "Configured backup unit does not exist on the server; configure the pre-existing unit before requesting a backup."
        } else {
            $Response.error = "Bounded action failed; inspect the reported unit result and noninteractive sudo status."
        }
    }
    return $Response
}

function Get-RecentServerLogs {
    param([object]$Arguments)
    $Lines = Get-ObjectProperty $Arguments "lines"
    if ($null -eq $Lines) { $Lines = 50 }
    if ($Lines -isnot [ValueType] -or $Lines -is [bool] -or
        [double]$Lines -ne [math]::Truncate([double]$Lines) -or
        [double]$Lines -lt 1 -or [double]$Lines -gt 200) {
        return @{ success = $false; error = "lines must be an integer between 1 and 200." }
    }
    $LogPath = "$script:ServerRoot/logs/latest.log"
    return Invoke-RemoteFixedCommand -Command "tail -n $([int]$Lines) $(Get-PosixQuotedArgument $LogPath)"
}

function Search-ServerLogs {
    param([object]$Arguments)
    $Query = Get-ObjectProperty $Arguments "query"
    $Limit = Get-ObjectProperty $Arguments "limit"
    if ($null -eq $Query -or $Query -isnot [string] -or
        [string]::IsNullOrWhiteSpace($Query) -or $Query.Length -gt 200) {
        return @{ success = $false; error = "query must contain 1 to 200 characters." }
    }
    if ($null -eq $Limit) { $Limit = 50 }
    if ($Limit -isnot [ValueType] -or $Limit -is [bool] -or
        [double]$Limit -ne [math]::Truncate([double]$Limit) -or
        [double]$Limit -lt 1 -or [double]$Limit -gt 100) {
        return @{ success = $false; error = "limit must be an integer between 1 and 100." }
    }
    $LogPath = "$script:ServerRoot/logs/latest.log"
    $QuotedQuery = Get-PosixQuotedArgument $Query
    $QuotedLogPath = Get-PosixQuotedArgument $LogPath
    $Command = "if test -r $QuotedLogPath; then grep -n -i -F -- $QuotedQuery $QuotedLogPath | tail -n $([int]$Limit); else echo 'Log file is not readable.' >&2; exit 2; fi"
    $Result = Invoke-RemoteFixedCommand -Command $Command
    return @{
        success = $Result.success
        exit_code = $Result.exit_code
        query = $Query
        matches = $Result.output
        has_matches = -not [string]::IsNullOrWhiteSpace($Result.output)
    }
}

function Get-OnlinePlayers {
    $AwkProgram = @'
/ joined the game$/ {
    name = $0
    sub(/^.*: /, "", name)
    sub(/ joined the game$/, "", name)
    if (!(name in online)) { online[name] = 1; online_count++ }
    saw_event = 1
}
/ left the game$/ {
    name = $0
    sub(/^.*: /, "", name)
    sub(/ left the game$/, "", name)
    if (name in online) { delete online[name]; online_count-- }
    saw_event = 1
}
END {
    if (!saw_event) print "__NO_EVENTS__"
    else if (online_count == 0) print "__NO_PLAYERS__"
    else for (name in online) print name
}
'@
    $LogPath = "$script:ServerRoot/logs/latest.log"
    $Command = "if test -r $(Get-PosixQuotedArgument $LogPath); then awk $(Get-PosixQuotedArgument $AwkProgram) $(Get-PosixQuotedArgument $LogPath) | sort; else echo 'Log file is not readable.' >&2; exit 2; fi"
    $Result = Invoke-RemoteFixedCommand -Command $Command
    if (-not $Result.success) {
        return @{
            success = $false
            exit_code = $Result.exit_code
            error = $Result.output
            source = $LogPath
        }
    }
    $Names = @($Result.output -split "`r?`n" | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })
    if ($Names -contains "__NO_EVENTS__") {
        $Status = "insufficient_log_events"
        $Players = @()
    } elseif ($Names -contains "__NO_PLAYERS__" -or $Names.Count -eq 0) {
        $Status = "none_inferred_from_log"
        $Players = @()
    } else {
        $Status = "players_inferred_from_log"
        $Players = $Names
    }
    return @{
        success = $true
        source = $LogPath
        status = $Status
        players = $Players
        note = "Inferred from join/leave events in the current log, not an authoritative live query."
    }
}

function Get-RecentPlayerLogins {
    param([object]$Arguments)
    $Limit = Get-ObjectProperty $Arguments "limit"
    if ($null -eq $Limit) { $Limit = 10 }
    if ($Limit -isnot [ValueType] -or $Limit -is [bool] -or
        [double]$Limit -ne [math]::Truncate([double]$Limit) -or
        [double]$Limit -lt 1 -or [double]$Limit -gt 50) {
        return @{ success = $false; error = "limit must be an integer between 1 and 50." }
    }
    $LogPath = "$script:ServerRoot/logs/latest.log"
    $QuotedLogPath = Get-PosixQuotedArgument $LogPath
    $Command = "if test -r $QuotedLogPath; then grep -n -F -- ' joined the game' $QuotedLogPath | tail -n $([int]$Limit); else echo 'Log file is not readable.' >&2; exit 2; fi"
    $Result = Invoke-RemoteFixedCommand -Command $Command
    return @{
        success = $Result.success
        exit_code = $Result.exit_code
        source = $LogPath
        limit = [int]$Limit
        logins = $Result.output
    }
}

function Get-BackupInventory {
    $FindCommand = "find $(Get-PosixQuotedArgument $script:BackupRoot) -maxdepth 7 -type f \( -path '*/backups/*' -o -path '*/backup/*' -o -iname '*backup*.zip' -o -iname '*backup*.tar*' -o -iname '*backup*.7z' -o -iname '*backup*.bak' \)"
    $Command = "$FindCommand -printf x | wc -c; $FindCommand -printf '%T@|%s|%p\n' | sort -rn | head -n 20"
    $Result = Invoke-RemoteFixedCommand -Command $Command
    if (-not $Result.success) {
        return @{ success = $false; exit_code = $Result.exit_code; error = $Result.output }
    }
    $OutputLines = @($Result.output -split "`r?`n")
    $Count = 0
    if ($OutputLines.Count -eq 0 -or
        -not [int]::TryParse($OutputLines[0].Trim(), [ref]$Count)) {
        return @{ success = $false; error = "Could not parse the backup inventory count."; output = $Result.output }
    }
    return @{
        success = $true
        root = $script:BackupRoot
        max_depth = 7
        counted_files = $Count
        counting_rule = "Files inside directories named backup/backups, plus files named with backup archive extensions."
        newest_matches = @($OutputLines | Select-Object -Skip 1 | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })
    }
}

function Get-ObservationArgumentError {
    param([string]$Operation, [object]$Arguments)
    $AllowedArguments = @{
        get_server_health = @()
        get_recent_server_logs = @("lines")
        search_server_logs = @("query", "limit")
        get_online_players = @()
        get_recent_player_logins = @("limit")
        count_backups = @()
        list_whitelist = @()
    }
    if (-not $AllowedArguments.ContainsKey($Operation)) {
        return "Unknown read-only operation."
    }
    $ArgumentNames = @(
        $Arguments.PSObject.Properties |
            Where-Object { $_.MemberType -eq "NoteProperty" } |
            ForEach-Object { $_.Name }
    )
    $Extra = @($ArgumentNames | Where-Object { $_ -notin $AllowedArguments[$Operation] })
    if ($Extra.Count -gt 0) {
        return "Unsupported operation argument."
    }
    return $null
}

function Invoke-Observation {
    param([string]$Operation, [object]$Arguments)
    $ArgumentError = Get-ObservationArgumentError $Operation $Arguments
    if ($ArgumentError) {
        return @{ success = $false; error = $ArgumentError }
    }

    switch ($Operation) {
        "get_server_health" { return Get-ServerHealth }
        "get_recent_server_logs" {
            if (-not (Test-RemotePath $script:ServerRoot)) {
                return @{ success = $false; error = "MINECRAFT_SERVER_ROOT must be a safe absolute path under /home." }
            }
            return Get-RecentServerLogs $Arguments
        }
        "search_server_logs" {
            if (-not (Test-RemotePath $script:ServerRoot)) {
                return @{ success = $false; error = "MINECRAFT_SERVER_ROOT must be a safe absolute path under /home." }
            }
            return Search-ServerLogs $Arguments
        }
        "get_online_players" {
            if (-not (Test-RemotePath $script:ServerRoot)) {
                return @{ success = $false; error = "MINECRAFT_SERVER_ROOT must be a safe absolute path under /home." }
            }
            return Get-OnlinePlayers
        }
        "get_recent_player_logins" {
            if (-not (Test-RemotePath $script:ServerRoot)) {
                return @{ success = $false; error = "MINECRAFT_SERVER_ROOT must be a safe absolute path under /home." }
            }
            return Get-RecentPlayerLogins $Arguments
        }
        "count_backups" {
            if (-not (Test-RemotePath $script:BackupRoot)) {
                return @{ success = $false; error = "MINECRAFT_BACKUP_ROOT must be a safe absolute path under /home." }
            }
            return Get-BackupInventory
        }
        "list_whitelist" { return Get-Whitelist }
    }
}

$Result = $null
try {
    $Json = [Console]::In.ReadToEnd()
    $Request = ConvertFrom-Json -InputObject $Json
    if ($Request.version -ne 1 -or [string]::IsNullOrWhiteSpace([string]$Request.operation) -or
        $null -eq $Request.arguments -or $Request.arguments -isnot [pscustomobject]) {
        throw "Expected a version 1 request with operation and object arguments."
    }
    $AllowedRequestFields = @("version", "operation", "arguments")
    if ($Request.operation -eq "action") {
        $AllowedRequestFields += "action_id"
    }
    $UnexpectedRequestFields = @(
        $Request.PSObject.Properties.Name |
            Where-Object { $_ -notin $AllowedRequestFields }
    )
    if ($UnexpectedRequestFields.Count -gt 0) {
        throw "Request contains unsupported fields."
    }
    $script:ServerRoot = $env:MINECRAFT_SERVER_ROOT
    $script:BackupRoot = $env:MINECRAFT_BACKUP_ROOT
    if ($Request.operation -eq "action") {
        $Result = Invoke-BoundedAction ([string]$Request.action_id) $Request.arguments
    } else {
        $ArgumentError = Get-ObservationArgumentError ([string]$Request.operation) $Request.arguments
        if ($ArgumentError) {
            $Result = @{ success = $false; error = $ArgumentError }
        } else {
            $script:SshAlias = $env:MINECRAFT_SSH_ALIAS
            if ([string]::IsNullOrWhiteSpace($script:SshAlias) -or
                $script:SshAlias -notmatch '\A[A-Za-z0-9][A-Za-z0-9_.-]*\z') {
                throw "Set MINECRAFT_SSH_ALIAS to a valid SSH config alias."
            }
            $script:ServiceName = $env:MINECRAFT_SERVICE_NAME
            if ($Request.operation -eq "get_server_health" -and
                -not (Test-SystemdServiceUnit $script:ServiceName)) {
                throw "Set MINECRAFT_SERVICE_NAME to a valid systemd .service unit name."
            }
            if ($Request.operation -eq "list_whitelist") {
                $RconConfigurationError = Get-RconConfigurationError
                if ($RconConfigurationError) {
                    $Result = @{ success = $false; error = $RconConfigurationError }
                } else {
                    $Result = Invoke-Observation ([string]$Request.operation) $Request.arguments
                }
            } else {
            $Result = Invoke-Observation ([string]$Request.operation) $Request.arguments
            }
        }
    }
} catch {
    $Result = @{ success = $false; error = $_.Exception.Message }
}
$Result | ConvertTo-Json -Depth 10 -Compress
