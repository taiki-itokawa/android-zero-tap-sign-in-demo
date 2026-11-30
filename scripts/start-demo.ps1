# Windows PowerShell 5.1 (included with Windows).
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)

function Invoke-Docker {
    & docker @args
    if ($LASTEXITCODE -ne 0) { throw "docker $($args -join ' ') failed (exit $LASTEXITCODE)." }
}

function Get-TunnelHostname {
    $container = Invoke-Docker compose ps -q tunnel
    if (-not $container) { throw 'Tunnel exited. See docker compose logs tunnel.' }
    # A restarted container keeps its logs. Only consider the current run.
    $started = Invoke-Docker inspect --format '{{.State.StartedAt}}' $container
    $deadline = (Get-Date).AddMinutes(2)
    do {
        $logs = Invoke-Docker compose logs --no-color --since $started tunnel
        $found = [regex]::Matches(($logs -join "`n"), 'https://([a-z0-9-]+\.trycloudflare\.com)(?=\s|/|$)')
        if ($found.Count) { return $found[$found.Count - 1].Groups[1].Value }
        if ((Invoke-Docker inspect --format '{{.State.Running}}' $container) -ne 'true') { break }
        Start-Sleep -Seconds 2
    } while ((Get-Date) -lt $deadline)
    throw 'No public hostname was issued. See docker compose logs tunnel, then rerun start-demo.cmd.'
}

function Save-Text($path, $content) {
    if ([IO.File]::Exists($path) -and [IO.File]::ReadAllText($path) -ceq $content) { return }
    $temp = "$path.$([guid]::NewGuid()).tmp"
    try {
        [IO.File]::WriteAllText($temp, $content, [Text.UTF8Encoding]::new($false))
        if ([IO.File]::Exists($path)) {
            [IO.File]::Replace($temp, $path, [System.Management.Automation.Language.NullString]::Value)
        } else {
            [IO.File]::Move($temp, $path)
        }
    } finally {
        if ([IO.File]::Exists($temp)) { [IO.File]::Delete($temp) }
    }
}

try {
    Invoke-Docker compose up -d tunnel
    $hostname = Get-TunnelHostname
    Write-Host "Tunnel: https://$hostname"

    # Compose gives shell variables precedence over .env. Set both so the
    # current invocation and subsequent Compose commands agree.
    $env:RP_ID = $hostname
    $dotenv = Join-Path (Get-Location).Path '.env'
    $content = if ([IO.File]::Exists($dotenv)) { [IO.File]::ReadAllText($dotenv) } else { '' }
    $assignment = [regex]'(?m)^[ \t]*(?:export[ \t]+)?RP_ID[ \t]*=[^\r\n]*'
    if ($assignment.IsMatch($content)) {
        $content = $assignment.Replace($content, "RP_ID=$hostname")
    } else {
        if ($content -and -not $content.EndsWith("`n")) { $content += "`r`n" }
        $content += "RP_ID=$hostname`r`n"
    }
    Save-Text $dotenv $content
    Invoke-Docker compose up --build -d --wait --wait-timeout 90 backend
    Save-Text (Join-Path (Get-Location).Path 'android/.tunnel-host') "$hostname`n"

    # The backend can be healthy before Cloudflare DNS and routing are ready.
    $deadline = (Get-Date).AddMinutes(2)
    do {
        try {
            $links = Invoke-RestMethod "https://$hostname/.well-known/assetlinks.json" -TimeoutSec 6 -MaximumRedirection 0
            if ($links.relation -contains 'delegate_permission/common.get_login_creds') {
                Write-Host "Ready: https://$hostname/healthz"
                Write-Host 'Open the android folder in Android Studio and run the app.'
                exit 0
            }
            $reason = 'Unexpected Digital Asset Links response.'
        } catch {
            $reason = $_.Exception.Message
        }
        Start-Sleep -Seconds 2
    } while ((Get-Date) -lt $deadline)
    throw "Public HTTPS check failed: $reason Rerun start-demo.cmd to retry."
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
