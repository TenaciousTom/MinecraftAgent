function Get-RconConfigurationError {
    $script:RconPort = $env:MINECRAFT_RCON_PORT
    $Port = 0
    if ([string]::IsNullOrWhiteSpace($script:RconPort) -or
        $script:RconPort -notmatch '\A[0-9]{1,5}\z' -or
        -not [int]::TryParse($script:RconPort, [ref]$Port) -or
        $Port -lt 1 -or $Port -gt 65535) {
        return "Set MINECRAFT_RCON_PORT to the configured RCON port (1-65535)."
    }
    if ([string]::IsNullOrEmpty($env:MINECRAFT_RCON_PASSWORD) -or
        $env:MINECRAFT_RCON_PASSWORD.Length -gt 1024 -or
        $env:MINECRAFT_RCON_PASSWORD.Contains([char]0)) {
        return "Set a valid local-only MINECRAFT_RCON_PASSWORD; it is sent only through the loopback SSH tunnel."
    }
    $script:SshAlias = $env:MINECRAFT_SSH_ALIAS
    if ([string]::IsNullOrWhiteSpace($script:SshAlias) -or
        $script:SshAlias -notmatch '\A[A-Za-z0-9][A-Za-z0-9_.-]*\z') {
        return "Set MINECRAFT_SSH_ALIAS to a valid SSH config alias."
    }
    return $null
}

function Get-RconTunnelArguments {
    param([int]$LocalPort, [int]$RemotePort, [string]$SshAlias)
    if ($LocalPort -lt 1 -or $LocalPort -gt 65535 -or
        $RemotePort -lt 1 -or $RemotePort -gt 65535 -or
        $SshAlias -notmatch '\A[A-Za-z0-9][A-Za-z0-9_.-]*\z') {
        throw "RCON tunnel configuration is invalid."
    }
    return @(
        "-N",
        "-o", "BatchMode=yes",
        "-o", "ExitOnForwardFailure=yes",
        "-o", "ConnectTimeout=10",
        "-o", "ServerAliveInterval=15",
        "-o", "ServerAliveCountMax=2",
        "-L", "127.0.0.1:${LocalPort}:127.0.0.1:${RemotePort}",
        $SshAlias
    )
}

function Get-FreeLoopbackPort {
    $Listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, 0)
    try {
        $Listener.Start()
        return [int]$Listener.LocalEndpoint.Port
    } finally {
        $Listener.Stop()
    }
}

function Start-LoopbackRconTunnel {
    if (-not (Get-Command ssh.exe -ErrorAction SilentlyContinue)) {
        throw "OpenSSH client ssh.exe was not found on PATH."
    }
    $LocalPort = Get-FreeLoopbackPort
    $Arguments = Get-RconTunnelArguments $LocalPort ([int]$script:RconPort) $script:SshAlias
    $StartInfo = [System.Diagnostics.ProcessStartInfo]::new()
    $StartInfo.FileName = (Get-Command ssh.exe -ErrorAction Stop).Source
    $StartInfo.Arguments = $Arguments -join " "
    $StartInfo.UseShellExecute = $false
    $StartInfo.CreateNoWindow = $true
    $StartInfo.RedirectStandardOutput = $true
    $StartInfo.RedirectStandardError = $true
    $StartInfo.EnvironmentVariables.Remove("MINECRAFT_RCON_PASSWORD")
    $Process = [System.Diagnostics.Process]::new()
    $Process.StartInfo = $StartInfo
    if (-not $Process.Start()) {
        throw "Could not start the SSH RCON tunnel."
    }

    try {
        $null = $Process.StandardOutput.ReadToEndAsync()
        $null = $Process.StandardError.ReadToEndAsync()
        $Deadline = [DateTime]::UtcNow.AddSeconds(10)
        while ([DateTime]::UtcNow -lt $Deadline) {
            if ($Process.HasExited) {
                throw "SSH could not establish the loopback-only RCON tunnel."
            }
            $Probe = [System.Net.Sockets.TcpClient]::new()
            try {
                $Connect = $Probe.BeginConnect([System.Net.IPAddress]::Loopback, $LocalPort, $null, $null)
                if ($Connect.AsyncWaitHandle.WaitOne(250)) {
                    $Probe.EndConnect($Connect)
                    return @{ process = $Process; local_port = $LocalPort }
                }
            } catch [System.Net.Sockets.SocketException] {
            } finally {
                $Probe.Dispose()
            }
            Start-Sleep -Milliseconds 100
        }
        throw "SSH did not open the loopback-only RCON tunnel in time."
    } catch {
        if (-not $Process.HasExited) {
            Stop-Process -Id $Process.Id -Force -ErrorAction SilentlyContinue
        }
        $Process.Dispose()
        throw
    }
}

function Read-RconBytes {
    param([System.IO.Stream]$Stream, [int]$Count)
    $Buffer = [byte[]]::new($Count)
    $Offset = 0
    while ($Offset -lt $Count) {
        $Read = $Stream.Read($Buffer, $Offset, $Count - $Offset)
        if ($Read -le 0) {
            throw "RCON connection closed while reading a response."
        }
        $Offset += $Read
    }
    return ,$Buffer
}

function Read-RconPacket {
    param([System.IO.Stream]$Stream)
    $LengthBytes = Read-RconBytes $Stream 4
    $Length = [BitConverter]::ToInt32($LengthBytes, 0)
    if ($Length -lt 10 -or $Length -gt 4096) {
        throw "RCON response packet length is invalid."
    }
    $Body = Read-RconBytes $Stream $Length
    return @{
        request_id = [BitConverter]::ToInt32($Body, 0)
        type = [BitConverter]::ToInt32($Body, 4)
        payload = [System.Text.Encoding]::UTF8.GetString($Body, 8, $Length - 10)
    }
}

function Write-RconPacket {
    param(
        [System.IO.Stream]$Stream,
        [int]$RequestId,
        [int]$Type,
        [string]$Payload
    )
    $PayloadBytes = [System.Text.Encoding]::UTF8.GetBytes($Payload)
    if ($PayloadBytes.Length -gt 4086) {
        throw "RCON request payload exceeds the allowed size."
    }
    $Length = $PayloadBytes.Length + 10
    $Packet = [byte[]]::new($Length + 4)
    [Array]::Copy([BitConverter]::GetBytes($Length), 0, $Packet, 0, 4)
    [Array]::Copy([BitConverter]::GetBytes($RequestId), 0, $Packet, 4, 4)
    [Array]::Copy([BitConverter]::GetBytes($Type), 0, $Packet, 8, 4)
    [Array]::Copy($PayloadBytes, 0, $Packet, 12, $PayloadBytes.Length)
    $Packet[$Packet.Length - 2] = 0
    $Packet[$Packet.Length - 1] = 0
    $Stream.Write($Packet, 0, $Packet.Length)
}

function Test-RconWhitelistCommand {
    param([string]$Command)
    return $Command -cmatch '\Awhitelist list\z' -or
        $Command -cmatch '\Awhitelist (add|remove) [A-Za-z0-9_]{3,16}\z'
}

function Invoke-RconCommand {
    param([string]$Command, [scriptblock]$TunnelFactory)
    if (-not (Test-RconWhitelistCommand $Command)) {
        return @{ success = $false; error = "Only fixed whitelist commands are permitted over RCON." }
    }
    $ConfigurationError = Get-RconConfigurationError
    if ($ConfigurationError) {
        return @{ success = $false; error = $ConfigurationError }
    }
    $Tunnel = $null
    $Client = $null
    $Stream = $null
    try {
        if ($TunnelFactory) {
            $Tunnel = & $TunnelFactory
        } else {
            $Tunnel = Start-LoopbackRconTunnel
        }
        $Client = [System.Net.Sockets.TcpClient]::new()
        $Client.ReceiveTimeout = 5000
        $Client.SendTimeout = 5000
        $Client.Connect([System.Net.IPAddress]::Loopback, [int]$Tunnel.local_port)
        $Stream = $Client.GetStream()
        Write-RconPacket $Stream 1 3 $env:MINECRAFT_RCON_PASSWORD
        $Auth = Read-RconPacket $Stream
        if ($Auth.request_id -ne 1 -or $Auth.type -ne 2) {
            return @{ success = $false; error = "RCON authentication failed; check the local secret and server RCON settings." }
        }
        Write-RconPacket $Stream 2 2 $Command
        $Reply = Read-RconPacket $Stream
        if ($Reply.request_id -ne 2 -or $Reply.type -ne 0) {
            return @{ success = $false; error = "RCON returned an unexpected command response." }
        }
        return @{ success = $true; output = $Reply.payload }
    } catch {
        return @{
            success = $false
            error = "RCON request failed; verify the server's loopback RCON listener, SSH forwarding, port, and local password."
        }
    } finally {
        if ($Stream) { $Stream.Dispose() }
        if ($Client) { $Client.Dispose() }
        if ($Tunnel -and $Tunnel.process -and -not $Tunnel.process.HasExited) {
            Stop-Process -Id $Tunnel.process.Id -Force -ErrorAction SilentlyContinue
        }
        if ($Tunnel -and $Tunnel.process) { $Tunnel.process.Dispose() }
    }
}

Export-ModuleMember -Function Get-RconConfigurationError, Get-RconTunnelArguments, Invoke-RconCommand
