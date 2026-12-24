# Optional Windows Toast / console alert checker for IPO Pulse
# Can be scheduled with Windows Task Scheduler (e.g., hourly during 10:00–16:00 IST).
param(
    [string]$BaseUrl = "http://127.0.0.1:8000",
    [switch]$Toast
)

$ErrorActionPreference = "Stop"
$res = Invoke-RestMethod -Uri "$BaseUrl/api/alerts" -TimeoutSec 10
if (-not $res.alerts -or $res.alerts.Count -eq 0) {
    Write-Host "No active IPO alerts right now." -ForegroundColor DarkGray
    exit 0
}

foreach ($a in $res.alerts) {
    Write-Host "[$($a.severity.ToUpper())] $($a.title) — $($a.message)" -ForegroundColor Cyan
}

if ($Toast) {
    $first = $res.alerts[0]
    [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
    [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
    $xml = New-Object Windows.Data.Xml.Dom.XmlDocument
    $escTitle = [System.Security.SecurityElement]::Escape("IPO Pulse: $($first.title)")
    $escMsg = [System.Security.SecurityElement]::Escape("$($first.message) (+$($res.alerts.Count - 1) more)")
    $xml.LoadXml("<toast><visual><binding template='ToastGeneric'><text>$escTitle</text><text>$escMsg</text></binding></visual></toast>")
    $notifier = [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("IPO Pulse")
    $notifier.Show([Windows.UI.Notifications.ToastNotification]::new($xml))
}
