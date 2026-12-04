param([Parameter(Mandatory=$true)][ValidateSet('Enable','Disable','Status')][string]$Action)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\pythonw.exe'
$link = Join-Path ([Environment]::GetFolderPath('Startup')) 'AI Model Observatory.lnk'
if ($Action -eq 'Enable') {
    if (-not (Test-Path -LiteralPath $python)) { throw 'Run amo.cmd install first.' }
    if (Test-Path -LiteralPath $link) { throw 'The AMO startup shortcut already exists.' }
    $shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut($link)
    $shortcut.TargetPath = $python
    $shortcut.WorkingDirectory = $root
    $shortcut.Arguments = '-m amo start'
    $shortcut.Description = 'AI Model Observatory local service'
    $shortcut.Save()
}
if ($Action -eq 'Disable' -and (Test-Path -LiteralPath $link)) {
    $shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut($link)
    if ($shortcut.TargetPath -ne $python) { throw 'This shortcut belongs to another installation.' }
    Remove-Item -LiteralPath $link
}
Write-Output (Test-Path -LiteralPath $link)
