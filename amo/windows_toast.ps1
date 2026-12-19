# Windows PowerShell 5.1 WinRT projection for unpackaged desktop applications.
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][ValidateSet('SetIdentity','CheckIdentity','Probe','Validate','ValidateDesktop','Send')][string]$Mode,
    [string]$Shortcut,
    [ValidatePattern('^[0-9a-f]{16}$')][string]$Tag
)
$ErrorActionPreference = 'Stop'
$amoId = 'AMO.ModelObservatory'
$amoClsid = 'd85e2cdb-3b46-44b7-85f5-69a7e0f31071'
function Get-AmoLinkProperties {
    if ('Amo.ShellProperties' -as [type]) { return }
    Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
namespace Amo {
  public static class ShellProperties {
    [StructLayout(LayoutKind.Sequential, Pack=4)]
    struct Key { public Guid fmt; public uint pid; }
    [StructLayout(LayoutKind.Explicit, Size=24)]
    struct Prop {
      [FieldOffset(0)] public ushort type;
      [FieldOffset(8)] public IntPtr pointer;
    }
    [ComImport, Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface Store {
      void GetCount(out uint count);
      void GetAt(uint index, out Key key);
      void GetValue(ref Key key, out Prop value);
      void SetValue(ref Key key, ref Prop value);
      void Commit();
    }
    [DllImport("shell32.dll", CharSet=CharSet.Unicode, PreserveSig=false)]
    static extern void SHGetPropertyStoreFromParsingName(string name, IntPtr context, uint flags, ref Guid iid, [MarshalAs(UnmanagedType.Interface)] out Store store);
    [DllImport("ole32.dll")] static extern int PropVariantClear(ref Prop value);
    static Key Property(uint pid) {
      return new Key { fmt = new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"), pid = pid };
    }
    static Store Open(string path, uint flags) {
      Store store;
      Guid iid = typeof(Store).GUID;
      SHGetPropertyStoreFromParsingName(path, IntPtr.Zero, flags, ref iid, out store);
      return store;
    }
    public static void Assign(string path, string id, Guid clsid) {
      Store store = Open(path, 2); // GPS_READWRITE
      Prop text = new Prop(), guid = new Prop();
      try {
        text.pointer = Marshal.StringToCoTaskMemUni(id); text.type = 31; // VT_LPWSTR
        guid.pointer = Marshal.AllocCoTaskMem(16); guid.type = 72; // VT_CLSID
        Marshal.StructureToPtr(clsid, guid.pointer, false);
        Key idKey = Property(5), clsidKey = Property(26);
        store.SetValue(ref idKey, ref text);
        store.SetValue(ref clsidKey, ref guid);
        store.Commit();
      } finally {
        PropVariantClear(ref guid); PropVariantClear(ref text); Marshal.ReleaseComObject(store);
      }
    }
    public static bool Matches(string path, string id, Guid clsid) {
      Store store = Open(path, 0);
      Prop text = new Prop(), guid = new Prop();
      try {
        Key idKey = Property(5), clsidKey = Property(26);
        store.GetValue(ref idKey, out text);
        store.GetValue(ref clsidKey, out guid);
        return text.type == 31 && text.pointer != IntPtr.Zero && Marshal.PtrToStringUni(text.pointer) == id
            && guid.type == 72 && guid.pointer != IntPtr.Zero
            && (Guid)Marshal.PtrToStructure(guid.pointer, typeof(Guid)) == clsid;
      } finally {
        PropVariantClear(ref guid); PropVariantClear(ref text); Marshal.ReleaseComObject(store);
      }
    }
  }
}
'@
}

function Get-DesktopPermission {
    if (-not [Environment]::UserInteractive) { return 'desktop_session_unavailable' }
    # Missing values are Windows defaults. Read only these policy values.
    $preferences = @(
        @('HKCU:\Software\Microsoft\Windows\CurrentVersion\PushNotifications','ToastEnabled',0),
        @('HKCU:\Software\Microsoft\Windows\CurrentVersion\Notifications\Settings\AMO.ModelObservatory','Enabled',0),
        @('HKCU:\Software\Microsoft\Windows\CurrentVersion\Notifications\Settings\AMO.ModelObservatory','ShowBanner',0),
        @('HKCU:\Software\Policies\Microsoft\Windows\CurrentVersion\PushNotifications','NoToastApplicationNotification',1),
        @('HKLM:\Software\Policies\Microsoft\Windows\CurrentVersion\PushNotifications','NoToastApplicationNotification',1)
    )
    foreach ($item in $preferences) {
        if (Test-Path -LiteralPath $item[0]) {
            $value = (Get-Item -LiteralPath $item[0]).GetValue($item[1],$null)
            if ($null -ne $value -and $value -eq $item[2]) { return 'notifications_disabled' }
        }
    }
    try {
        $manager = [Windows.UI.Notifications.ToastNotificationManager]::GetDefault()
        if ($manager.get_NotificationMode().ToString() -ne 'Unrestricted') { return 'quiet_mode' }
    } catch { return 'quiet_status_unavailable' }
    Initialize-DesktopTypes
    $state=0
    if ([Amo.PassiveCard]::SHQueryUserNotificationState([ref]$state) -ne 0) { return 'quiet_status_unavailable' }
    if ($state -ne 5) { return 'quiet_mode' } # QUNS_ACCEPTS_NOTIFICATIONS
    return 'allowed'
}

function Initialize-DesktopTypes {
    Add-Type -AssemblyName System.Windows.Forms
    Add-Type -AssemblyName System.Drawing
    if (-not ('Amo.PassiveCard' -as [type])) {
        Add-Type -ReferencedAssemblies System.Windows.Forms,System.Drawing -TypeDefinition @'
using System;
using System.Windows.Forms;
using System.Runtime.InteropServices;
namespace Amo {
 public class PassiveCard : Form {
    protected override bool ShowWithoutActivation { get { return true; } }
    protected override CreateParams CreateParams { get {
        var p=base.CreateParams; p.ExStyle |= 0x08000000 | 0x00000080; return p;
    } }
    [DllImport("shell32.dll")] public static extern int SHQueryUserNotificationState(out int state);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr window);
 }
}
'@
    }
}

function Invoke-DesktopReminder($document,[bool]$display) {
    if ($display -or $null -eq $document) {
        $permission=Get-DesktopPermission
        if ($permission -ne 'allowed') { return $permission }
    } else { Initialize-DesktopTypes } # Hidden layout validation never enters the message loop.
    $card=New-Object Amo.PassiveCard
    try {
        $card.ShowInTaskbar=$false
        $card.StartPosition='Manual'
        $card.FormBorderStyle='FixedToolWindow'
        $card.TopMost=$true
        $card.Text='Startrace'
        $card.ClientSize=New-Object Drawing.Size(394,132)
        $null=$card.Handle
        if ([Amo.PassiveCard]::IsWindowVisible($card.Handle)) { throw 'Window unexpectedly visible.' }
        if (-not $display -and $null -eq $document) { return 'desktop_available' }
        $rootNode=$document.DocumentElement
        $dest=$rootNode.GetAttribute('launch')
        if ($dest -notmatch '^http://127\.0\.0\.1:[1-9][0-9]{0,4}/#codex-monitor$' -or ([uri]$dest).Port -gt 65535) { throw 'Invalid destination.' }
        $textNodes=$document.GetElementsByTagName('text')
        if ($textNodes.Length -ne 2) { throw 'Invalid summary.' }
        $card.AccessibleName=$textNodes.Item(0).InnerText
        $title=New-Object Windows.Forms.Label
        $title.UseMnemonic=$false
        $title.Text=$textNodes.Item(0).InnerText
        $title.AutoEllipsis=$true
        $title.Location=New-Object Drawing.Point(12,10)
        $title.Size=New-Object Drawing.Size(370,26)
        $message=New-Object Windows.Forms.Label
        $message.UseMnemonic=$false
        $message.Text=$textNodes.Item(1).InnerText
        $message.Location=New-Object Drawing.Point(12,42)
        $message.Size=New-Object Drawing.Size(370,44)
        $open=New-Object Windows.Forms.Button
        $open.Text=$document.GetElementsByTagName('action').Item(0).GetAttribute('content')
        $open.Location=New-Object Drawing.Point(262,95)
        $open.Size=New-Object Drawing.Size(118,28)
        $open.Add_Click({
            try {
                $launch=New-Object Diagnostics.ProcessStartInfo($dest)
                $launch.UseShellExecute=$true
                $null=[Diagnostics.Process]::Start($launch)
            } finally { $card.Close() }
        })
        $card.Controls.AddRange([Windows.Forms.Control[]]@($title,$message,$open))
        $area=[Windows.Forms.Screen]::PrimaryScreen.WorkingArea
        $card.Location=New-Object Drawing.Point(($area.Right-$card.Width-12),($area.Bottom-$card.Height-12))
        if (-not $display) {
            if ([Amo.PassiveCard]::IsWindowVisible($card.Handle)) { throw 'Window unexpectedly visible.' }
            return 'desktop_valid'
        }
        $timer=New-Object Windows.Forms.Timer
        try {
            $timer.Interval=6500
            $timer.Add_Tick({ $timer.Stop(); $card.Close() })
            $shown=@{visible=$false}
            $card.Add_Shown({ $shown.visible=[Amo.PassiveCard]::IsWindowVisible($card.Handle); $timer.Start() })
            [Windows.Forms.Application]::Run($card)
            if ($shown.visible) { return 'desktop_shown' }
            return 'windows_notification_error'
        } finally { $timer.Dispose() }
    } finally { $card.Dispose() }
}

if ($Mode -in @('SetIdentity','CheckIdentity')) {
    if (-not $Shortcut -or [IO.Path]::GetExtension($Shortcut) -ne '.lnk') { throw 'A shortcut is required.' }
    $path = (Get-Item -LiteralPath $Shortcut).FullName
    Get-AmoLinkProperties
    if ($Mode -eq 'SetIdentity') {
        [Amo.ShellProperties]::Assign($path, $amoId, [Guid]$amoClsid)
    }
    [Amo.ShellProperties]::Matches($path, $amoId, [Guid]$amoClsid)
    return
}

try {
    if ($Mode -notin @('Validate','ValidateDesktop')) {
        $link = Join-Path ([Environment]::GetFolderPath('Programs')) 'AI Model Observatory.lnk'
        if (-not (Test-Path -LiteralPath $link -PathType Leaf)) { Write-Output 'not_registered'; return }
        Get-AmoLinkProperties
        if (-not [Amo.ShellProperties]::Matches($link, $amoId, [Guid]$amoClsid)) {
            Write-Output 'registration_conflict'; return
        }
    }
    $null = [Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,ContentType=WindowsRuntime]
    $null = [Windows.UI.Notifications.ToastNotification,Windows.UI.Notifications,ContentType=WindowsRuntime]
    $null = [Windows.Data.Xml.Dom.XmlDocument,Windows.Data.Xml.Dom.XmlDocument,ContentType=WindowsRuntime]
    if ($Mode -ne 'Probe') {
        [Console]::InputEncoding = New-Object System.Text.UTF8Encoding($false)
        $doc = New-Object Windows.Data.Xml.Dom.XmlDocument
        $doc.LoadXml([Console]::In.ReadToEnd())
        $toast = [Windows.UI.Notifications.ToastNotification]::new($doc)
        if ($Tag) { $toast.Tag = $Tag; $toast.Group = 'AMO.Monitor' }
        if ($Mode -eq 'Validate') { Write-Output 'valid'; return }
        if ($Mode -eq 'ValidateDesktop') { Invoke-DesktopReminder $doc $false; return }
    }
    $notifier = [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($amoId)
    try {
        $setting = $notifier.get_Setting().ToString()
    } catch {
        if ($_.Exception.GetBaseException().HResult.ToString('X8') -ne '80070490') { throw }
        # Windows may not create the sender's notification settings until
        # its first Toast. Respect the same policy as the desktop fallback.
        if ($Mode -eq 'Send') {
            $permission = Get-DesktopPermission
            if ($permission -ne 'allowed') { Write-Output $permission; return }
            try {
                $notifier.Show($toast)
                Write-Output 'submitted'
                return
            } catch {
                # A failed native submission can still use the passive card.
            }
        }
        Invoke-DesktopReminder $doc ($Mode -eq 'Send')
        return
    }
    if ($setting -ne 'Enabled') { Write-Output 'notifications_disabled'; return }
    if ($Mode -eq 'Probe') { Write-Output 'available'; return }
    $notifier.Show($toast)
    Write-Output 'submitted'
} catch {
    # Never echo notification text, stack traces or paths into the monitor audit.
    Write-Output 'windows_notification_error'
}
