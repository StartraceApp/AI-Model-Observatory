[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][ValidateSet('Enable','Disable','Status','Start')][string]$Action,
    [ValidateSet('All','Startup','Notifications')][string]$Component = 'All',
    [string]$StagingDirectory
)
$ErrorActionPreference = 'Stop'
if ($Action -eq 'Start') {
    if ($PSBoundParameters.ContainsKey('StagingDirectory') -or
        ($PSBoundParameters.ContainsKey('Component') -and $Component -ne 'Startup')) {
        throw 'Start only accepts the installed Startup shortcut.'
    }
    $Component = 'Startup'
}
$installRoot = (Get-Item -LiteralPath (Split-Path -Parent $PSScriptRoot)).FullName
$python = Join-Path $installRoot '.venv\Scripts\pythonw.exe'
$helper = Join-Path $installRoot 'amo\windows_toast.ps1'
if ($Action -in @('Enable','Start') -and -not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw 'Run amo.cmd install first.'
}
if ($StagingDirectory) {
    $staging = (Get-Item -LiteralPath $StagingDirectory).FullName
    $startupFolder = Join-Path $staging 'Startup'
    $programsFolder = Join-Path $staging 'Programs'
} else {
    $startupFolder = [Environment]::GetFolderPath('Startup')
    $programsFolder = [Environment]::GetFolderPath('Programs')
}
$ws = New-Object -ComObject WScript.Shell
$aumidParent = 'HKCU:\Software\Classes\AppUserModelId'
$aumidName = 'AMO.ModelObservatory'
$aumidPath = Join-Path $aumidParent $aumidName
$manageIdentity = -not $StagingDirectory -and $Component -in @('All','Notifications')
function Get-IdentityState {
    if (-not (Test-Path -LiteralPath $aumidPath)) { return 'absent' }
    $values = Get-ItemProperty -LiteralPath $aumidPath
    if ($values.AMOInstallRoot -eq $installRoot -and $values.DisplayName -in @('AI Model Observatory','Startrace')) { return 'installed' }
    return 'conflict'
}
function Remove-OwnedIdentity {
    if ((Get-IdentityState) -ne 'installed') { return }
    Remove-ItemProperty -LiteralPath $aumidPath -Name 'DisplayName','AMOInstallRoot'
    $key = Get-Item -LiteralPath $aumidPath
    if ($key.ValueCount -eq 0 -and $key.SubKeyCount -eq 0) {
        Remove-Item -LiteralPath $aumidPath
    }
}
if ($manageIdentity -and $Action -ne 'Status' -and (Get-IdentityState) -eq 'conflict') {
    throw 'The AMO notification registration already exists with a different owner.'
}
$targets = @()
if ($Component -in @('All','Notifications')) {
    $targets += @{ Component='Notifications'; Folder=$programsFolder; Args='-m amo open'; Description='AI Model Observatory local evidence' }
}
if ($Component -in @('All','Startup')) {
    $targets += @{ Component='Startup'; Folder=$startupFolder; Args='-m amo start'; Description='AI Model Observatory local service' }
}
function Get-LinkState($target) {
    if (-not (Test-Path -LiteralPath $target.Path)) { return 'absent' }
    $entry=Get-Item -LiteralPath $target.Path
    if ($entry.PSIsContainer -or ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint)) { return 'conflict' }
    $shortcut=$ws.CreateShortcut($target.Path)
    if ($shortcut.TargetPath -ne $python -or $shortcut.WorkingDirectory -ne $installRoot -or $shortcut.Arguments -cne $target.Args) {
        return 'conflict'
    }
    if ($target.Component -eq 'Notifications' -and -not (& $helper -Mode CheckIdentity -Shortcut $target.Path)) {
        return 'conflict'
    }
    return 'installed'
}

# Check ownership for all selected components before changing either shortcut.
foreach ($target in $targets) {
    if (-not $target.Folder) { throw 'The Windows shell folder is unavailable.' }
    $target.Path = Join-Path $target.Folder 'AI Model Observatory.lnk'
    $target.State=Get-LinkState $target
    if ($Action -ne 'Status' -and $target.State -eq 'conflict') {
        throw "AMO $($target.Component) shortcut belongs to another installation."
    }
}
if ($Action -eq 'Start') {
    $startup = $targets[0]
    if ($startup.State -ne 'installed') { throw 'The AMO Startup shortcut is not installed.' }
    # Let the Windows shell launch the verified login shortcut outside the invoking tool's job.
    $shell = New-Object -ComObject Shell.Application
    [void]$shell.ShellExecute($startup.Path, '', $installRoot, 'open', 0)
    [ordered]@{Startup='installed'; request='submitted'} | ConvertTo-Json -Compress
    return
}
$created=@()
try {
    foreach ($target in $targets) {
        if ($Action -eq 'Enable' -and $target.State -eq 'absent') {
            [IO.Directory]::CreateDirectory($target.Folder) | Out-Null
            $tempPath=Join-Path $target.Folder ('AMO-setup-'+[Guid]::NewGuid().ToString('N')+'.lnk')
            try {
                $shortcut=$ws.CreateShortcut($tempPath)
                $shortcut.TargetPath=$python
                $shortcut.WorkingDirectory=$installRoot
                $shortcut.Arguments=$target.Args
                $shortcut.Description=$target.Description
                $shortcut.WindowStyle=7
                $shortcut.Save()
                if ($target.Component -eq 'Notifications' -and -not (& $helper -Mode SetIdentity -Shortcut $tempPath)) {
                    throw 'Windows did not retain the AMO notification identity.'
                }
                # File.Move fails when the destination has appeared concurrently.
                [IO.File]::Move($tempPath,$target.Path)
                $created+=,$target
            } finally {
                if (Test-Path -LiteralPath $tempPath -PathType Leaf) { Remove-Item -LiteralPath $tempPath }
            }
        }
        if ($Action -eq 'Disable' -and (Get-LinkState $target) -eq 'installed') {
            Remove-Item -LiteralPath $target.Path
        }
    }
    if ($manageIdentity -and $Action -eq 'Enable' -and (Get-IdentityState) -eq 'absent') {
        # No -Force: an existing registration must never be overwritten.
        $newKey=New-Item -Path $aumidParent -Name $aumidName -ErrorAction Stop
        try {
            $newKey.SetValue('AMOInstallRoot',$installRoot)
            $newKey.SetValue('DisplayName','Startrace')
        } finally {
            $newKey.Close()
        }
    } elseif ($manageIdentity -and $Action -eq 'Disable') {
        Remove-OwnedIdentity
    }
} catch {
    foreach ($target in $created) {
        if ((Get-LinkState $target) -eq 'installed') { Remove-Item -LiteralPath $target.Path }
    }
    throw
}
$summary=[ordered]@{staged=[bool]$StagingDirectory}
foreach ($target in $targets) { $summary[$target.Component]=(Get-LinkState $target) }
if ($manageIdentity) { $summary['AUMID']=(Get-IdentityState) }
$summary | ConvertTo-Json -Compress
