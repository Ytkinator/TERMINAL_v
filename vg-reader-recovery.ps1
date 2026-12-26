# Called by the kiosk as Local Service, after closing the reader. No arguments.
$ErrorActionPreference = 'Stop'
$scheduler = New-Object -ComObject Schedule.Service
$scheduler.Connect()
$task = $scheduler.GetFolder('\').GetTask('EskimosVG-RestartZ2')
$actions = $task.Definition.Actions
if ($actions.Count -ne 1 -or $task.State -ne 3) { exit 2 }
$action = $actions.Item(1)
if ($action.Path -ne (Join-Path ([Environment]::SystemDirectory) 'pnputil.exe') -or
    $action.Arguments -notmatch '^/restart-device "(USB\\VID_0403&PID_1234\\[A-Z0-9_-]+)"$') { exit 3 }
$id = $Matches[1]
# Use the connected USB parent, never a COM number or the hub.
$devices = @(Get-PnpDevice -PresentOnly | Where-Object { $_.InstanceId -match '^USB\\VID_0403&PID_1234\\' })
if ($devices.Count -ne 1 -or $devices[0].InstanceId -ne $id) { exit 4 }
$last = $task.LastRunTime
if ($last -gt (Get-Date).AddSeconds(-60)) { exit 5 }
$null = $task.Run($null)
for ($i=0; $i -lt 50; $i++) {
    Start-Sleep -Milliseconds 250
    if ($task.State -eq 3 -and $task.LastRunTime -gt $last) {
        if ($task.LastTaskResult -ne 0) { exit 6 }
        exit 0
    }
}
exit 7
