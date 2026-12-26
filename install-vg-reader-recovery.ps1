# Run once as administrator on VG-01. The on-demand action is bound to this
# physical adapter. Local Service can read/run it, never change the command.
#Requires -RunAsAdministrator
$ErrorActionPreference = 'Stop'
$name = 'EskimosVG-RestartZ2'
$devices = @(Get-PnpDevice -PresentOnly | Where-Object { $_.InstanceId -match '^USB\\VID_0403&PID_1234\\' })
if ($devices.Count -ne 1 -or $devices[0].Status -ne 'OK') { throw 'Expected one healthy Z-2 adapter' }
$id = $devices[0].InstanceId
if ($id -notmatch '^USB\\VID_0403&PID_1234\\[A-Z0-9_-]+$' -or
    (Get-PnpDeviceProperty -InstanceId $id -KeyName 'DEVPKEY_Device_BusReportedDeviceDesc').Data -ne 'USB IronLogic RFID Adapter') {
    throw 'Unexpected USB device'
}
$system = [Environment]::SystemDirectory
$exe = Join-Path $system 'pnputil.exe'
if (!((& $exe /?) -match '/restart-device')) { throw 'PnPUtil restart is not supported' }
$scheduler = New-Object -ComObject Schedule.Service
$scheduler.Connect()
$task = $scheduler.NewTask(0)
$task.RegistrationInfo.Description = 'Restart the VG skipass reader only on a reader fault'
$task.Principal.UserId = 'S-1-5-18'
$task.Principal.LogonType = 5
$task.Principal.RunLevel = 1
$task.Settings.AllowDemandStart = $true
$task.Settings.MultipleInstances = 2
$task.Settings.DisallowStartIfOnBatteries = $false
$task.Settings.StopIfGoingOnBatteries = $false
$task.Settings.ExecutionTimeLimit = 'PT30S'
$action = $task.Actions.Create(0)
$action.Path = $exe
$action.WorkingDirectory = $system
$action.Arguments = '/restart-device "' + $id + '"'
$acl = 'D:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;GRGX;;;LS)'
# TASK_CREATE only. Never replace a previously registered action.
$null = $scheduler.GetFolder('\').RegisterTaskDefinition($name, $task, 2, 'S-1-5-18', $null, 5, $acl)
