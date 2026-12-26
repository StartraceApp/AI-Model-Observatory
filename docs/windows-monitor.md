# Windows 登录后台启动与桌面提醒

Windows 发行包解压到固定目录后，双击 `Install-AMO.cmd`，默认浏览器会自动连接。点击「一键启用」即可配置本机监控、登录启动、异常恢复、桌面通知、普通图标回执和回复指标。在「数据与设置」也可以一键补齐。安装或重开面板本身不会覆盖现有开关。推荐配置不新增自动发题或远程复核授权。如果过去已经授权自动复测，恢复监控也可能恢复这些任务，面板会在点击前说明。

在「数据与设置」里可以分别查看、设置或撤销登录启动、Windows 通知注册、普通图标回执及两项回复提示。Windows 登记只针对当前用户。通知注册用于建立本机通知渠道，是否展示提醒仍取决于星鉴提醒开关及 Windows 通知设置。关闭登录启动不影响本次已运行的服务。普通图标生效需要完全退出再重开 Codex。回复提示需在 Codex 审核，详见[首次使用](observed-codex.md)。

源码安装也可双击 `Install-AMO.cmd`。没有预构建面板时还需 Node.js 和 pnpm。开发者可用 `amo.cmd install` 同时构建浏览器扩展。如需手动设置，以下命令面向当前 Windows 用户。

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\windows-autostart.ps1 -Action Status
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\windows-autostart.ps1 -Action Enable
amo.cmd monitor enable
```

当前用户 Startup 下的 `AI Model Observatory.lnk` 以项目目录为工作目录，通过 `.venv\Scripts\pythonw.exe -m amo start` 在下次交互式登录时启动后台服务。服务读取本机监控开关。若使用自定义 `AMO_HOME` 或 `AMO_PORT`，登录用户的持久环境需包含相同值。Windows「启动应用」和组织策略也会影响实际登录启动。

开始菜单 Programs 下的同名快捷方式含 AppUserModelID `AMO.ModelObservatory` 及占位 ToastActivatorCLSID。安装器还为当前应用创建专属的 `HKCU\Software\Classes\AppUserModelId\AMO.ModelObservatory`，保存 `AMOInstallRoot` 与 `DisplayName` 两个字符串。前者用于核对安装所有者，后者用于系统显示。Windows 用户的勿扰、横幅与通知偏好均按只读方式查询。`-ExecutionPolicy Bypass` 作用于当次 PowerShell 进程。[Microsoft 桌面通知身份说明](https://learn.microsoft.com/en-us/windows/win32/shell/enable-desktop-toast-with-appusermodelid) · [Windows Community Toolkit 的当前用户 AUMID 实现](https://github.com/CommunityToolkit/WindowsCommunityToolkit/blob/rel/7.1.0/Microsoft.Toolkit.Uwp.Notifications/Toasts/Compat/ToastNotificationManagerCompat.cs)

普通安装状态返回 `Startup`、`Notifications`、`AUMID`。各项可为 `installed`、`absent` 或 `conflict`。重复启用保留匹配的快捷方式和登记信息，遇到其他所有者时停止。可用 `-Component Startup` 或 `-Component Notifications` 单独管理。传入 `-StagingDirectory` 和已存在的普通临时目录，可以在该目录下构造并检查两个快捷方式，登记表操作仅用于普通安装。

## 异常退出后自动恢复

Windows 登录启动项、`amo.cmd start` 和 `Start.cmd` 会为本机服务启动一个独立的守护进程。它等待当前服务进程退出，平时无需定时访问网页。它沿用当前用户的服务设置，不新增系统服务、计划任务或登录启动项。直接用 `amo.cmd serve` 做前台调试时不会自动启动守护。

运行 `amo.cmd status` 查看状态。`running` 表示本机服务有响应，`managed` 表示进程属于本机当前数据目录与端口，`watching` 表示守护进程在运行。实际采集开关和最近采集时间请用 `amo.cmd monitor status` 核对。

异常恢复默认开启，可在「数据与设置」独立关闭。关闭后，正在运行的服务和监控照常工作，守护进程在异常退出时不再重启服务。守护进程已连接、异常恢复开启且监控未暂停时，后台异常退出后等待 2 秒尝试重启。若服务再次退出或未成功启动，后续两次分别等待 10 秒和 30 秒。连续运行满 5 分钟后重置次数。重试用尽后停止尝试，服务日志 `service.log` 会记录 `retry limit reached`。排查故障后可用下节命令恢复。

- `amo.cmd stop` 会同时取消等待中的恢复。正常退出、关闭监控、暂停采集、安装更新和 [Windows 会话正在结束](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-getsystemmetrics)时，守护进程不会发起重启。
- `amo.cmd monitor disable` 会关闭采集并暂停异常恢复，仍可打开本机面板。用 `amo.cmd monitor enable` 再次开启。禁用登录启动项还会停用下面的双进程恢复，不影响仍在运行的守护进程。
- 「后台离线」表示最后一次监测心跳已超过 60 秒。星鉴不会结束响应慢的进程。Windows 上若服务和守护进程意外一起消失，已信任的回复链接钩子可在下一次普通提问时用本机原登录启动项尝试恢复。需要当前开机期间服务正常运行过至少 5 分钟、进程登记吻合、两个进程均已消失、端口空闲，且监控、异常恢复和登录启动仍开启。仅适用于默认数据目录和端口。每次异常退出最多提交一次启动请求，无需新增系统任务。
- 主动停止、正常退出、监控暂停、更新安装中、进程身份不明确或守护进程重试失败时不执行这项恢复。没有新提问便不会触发。手动恢复可用下节命令。离线时已错过的实时回执可能无法补齐。

## 维护后恢复后台

安装了登录启动项的电脑，在当前用户登录 Windows 后启动星鉴。开机停留在登录界面时，星鉴尚未启动。启动项只在登录时执行一次。若后台随宿主更新退出，或维护时已正常停止，可在项目目录运行下列命令，无需重新登录。

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\windows-autostart.ps1 -Action Start
```

`Start` 会检查当前用户登录快捷方式的目标、工作目录和参数，再请 [Windows Shell](https://learn.microsoft.com/en-us/windows/win32/shell/shell-shellexecute) 打开它。这样可以降低临时维护工具结束时一并关闭后台的风险。它沿用原来的监控开关，可给已运行的服务补上守护进程，无需停服，不创建快捷方式或修改注册表。缺少启动项、归属不符或指定了暂存目录时会拒绝执行。

返回 `request=submitted` 表示已发出启动请求。等几秒后运行 `amo.cmd status`，确认 `running`、`managed` 和 `watching` 都为 `true`。若已开启监控，再用 `amo.cmd monitor status` 核对 `last_scan_at` 是否持续更新。

## 告警与点击

实际告警使用固定类别标题及一至两项结构化证据，例如达到周比较阈值的组数、序贯证据值与阈值、模型重路由次数或客户端报告的前后标识。打开证据使用当前本机端口，默认地址为 `http://127.0.0.1:18765/#codex-monitor`。按钮地址由本机配置生成，Dashboard 保留原有配对要求。

|投递模式|用户可见行为|
|---|---|
|`windows_toast`|当 AMO 的 Windows 通知器返回 Enabled，使用系统 WinRT Toast。主体和「查看本机证据」按钮均可打开本机证据页。`delivered=true` 表示 Windows 已接受提交，同一条告警的重试使用相同的通知中心标签。实际横幅、通知中心与锁屏行为取决于 Windows 设置。|
|`windows_desktop`|WinRT 首次读取此应用通知设置可能返回 `0x80070490`。仅在系统偏好和当前桌面状态允许时，实际投递会先尝试原生通知。提交失败才尝试约 6.5 秒的右下角非激活卡片。|
|`dashboard`|本机证据保留在面板。状态中的错误码可说明偏好、会话或系统限制。|

使用桌面卡片前，助手检查当前用户的 Toast 总开关、AMO 的 Enabled 与 ShowBanner、用户与机器的禁止通知策略，以及 WinRT 的 NotificationMode 和 Shell 的当前可接受提醒状态。每次实际投递都重新检查。系统勿扰、演示、全屏、用户离席、非交互会话或无法可靠查询勿扰时保留面板提醒。卡片使用 `WS_EX_NOACTIVATE` 并仅在用户点击按钮后打开浏览器。显式禁用的本机通知始终遵守用户偏好。[Windows 通知模式](https://learn.microsoft.com/en-us/uwp/api/windows.ui.notifications.toastnotificationmode) · [Shell 通知状态](https://learn.microsoft.com/en-us/windows/win32/api/shellapi/nf-shellapi-shqueryusernotificationstate) · [系统通知 XML](https://learn.microsoft.com/windows/apps/develop/notifications/app-notifications/app-notifications-schema)

`not_registered` 表示缺少通知身份快捷方式，`registration_conflict` 表示它的身份与 AMO 不匹配。`notifications_disabled`、`quiet_mode`、`quiet_status_unavailable` 和 `desktop_session_unavailable` 分别对应禁用、静默环境、勿扰状态未知和没有可用的交互桌面。`windows_notification_error` 或 `notification_timeout` 表示调用出错或超时。状态探测最多缓存 30 秒。

## 卸载与验证

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\windows-autostart.ps1 -Action Disable -Component Startup
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\windows-autostart.ps1 -Action Disable
amo.cmd monitor disable
```

卸载通知组件时清除本安装拥有的开始菜单快捷方式及两个 AUMID 登记值，只有专属键已空时才删除该键。后台服务可用 AMO 的停止命令管理。通知、登录启动和业务监控开关可分别停用。

Windows 11 build 26200 的实机检查确认两个快捷方式与 AUMID 正确登记，Shell 识别 AMO，通知服务正在运行。AMO 通知器设置读取仍返回 `0x80070490`（Element not found）。在当前允许提醒的交互会话中，生产 `delivery_status` 返回 `windows_desktop`、`available=true`，系统已成功构造隐藏的完整卡片。验证没有制造可见测试告警。

运行 `python -m pytest -q tests/test_monitor_notify.py` 可复验隔离快捷方式、所有者冲突、WinRT 对象及隐藏卡片构造、安静模式跳过、结构化证据过滤和投递结果映射。实际投递成功需有后续真实告警。
