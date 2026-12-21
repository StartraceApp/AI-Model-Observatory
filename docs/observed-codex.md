# 在 Windows 版 Codex 中查看回复型号

## 首次使用

1. 把整个 Windows 压缩包解压到固定、可写的目录。准备 uv 或带有 py 启动器的 Python 3.12，首次安装通常需要联网下载 Python 依赖。安装包包含前端、34 款文本模型的主评分和辅助评分，以及 96 个模型标识，无需另行采样。安装程序会保留已有的本机参考库。
2. 双击 `Install-AMO.cmd`。浏览器自动连接后，点击「一键启用」。星鉴会依次配置本机监控、登录启动、异常重启、Windows 通知、普通图标回执和两项回复提示。想稍后再做，可在「数据与设置」启用。再次安装保留已有设置。双击 `Start.cmd` 可随时重连。
3. 在 Codex 的 Hooks 设置或 `/hooks` 核对新增的 UserPromptSubmit 和 Stop 钩子，确认信任后才能使用对应提示。星鉴不会自动授予信任。遇到重复、冲突或非标准配置时，原文件保持不变。各项可在星鉴「数据与设置」中单独调整。
4. **以后还用原图标**。保存工作并完全退出 Codex（部分版本显示为 ChatGPT，注意托盘），再从原来的图标打开。如果未选推荐配置，可在设置中启用普通图标回执，或双击 `Codex-Receipts.cmd` 输入 Y。若启动器未继承新设置，请注销 Windows 后重新登录。接入无法补回之前的响应。
5. 如果仅使用星鉴面板，可不启用回复提示。手动配置终稿提示的方法见下节。

接入前会用系统 .NET Framework 编译独立的本机启动器，验证它和已装桌面包返回相同的 CLI 版本。随后仅登记当前用户的 `CODEX_CLI_PATH`，其他使用这个变量的程序也可能调用此入口。保留已有自定义值。启动器位于当前用户的 `%LOCALAPPDATA%\AMO\DesktopReceipt`，每次从 Windows 包目录重新定位官方 CLI。只有匹配的本地桌面 app-server 且监测开关允许时才启用诊断。星鉴的解释器缺失或监控暂停时，启动器直接运行官方 CLI。

若不希望改变用户环境，仍可完全退出桌面端后使用 `Codex-Observed.cmd`，输入 Y 只对本次启动开启回执。已有其他自定义 CLI 或远程 app-server 时请保留原配置。

## 遇到连接中断

启用或修复原图标回执前，星鉴在临时目录中用独立配置验证官方 CLI 版本、回执进程就绪状态和 [Codex 本地初始化](https://developers.openai.com/codex/app-server/)。检查不创建聊天或发题。失败时保留原启动入口，独立的后台监控仍可运行。检查通过也无法保证具体账号、企业策略或网络允许后续连接。

- **Codex 本身无法连接**。若问题出现在接入之后，在「数据与设置 → 启动与接入」点「恢复 Codex 默认启动」。面板不可用时，双击 `Codex-Receipts.cmd` 输入 R。完全退出 Codex 再打开，必要时注销并重新登录 Windows。若仍中断，请检查 Codex 客户端与网络，单凭中断提示无法判断是否被安全策略拦截。
- **星鉴的实时推送中断**。如果本机服务仍可访问，面板会每 5 秒刷新并自动尝试恢复推送。若提示服务不可用或配对已过期，可双击 `Start.cmd`。同一浏览器里未连接的回复详情页会自动重连。
- **只有回复旁的提示没有出现**。先核对[钩子审核](https://developers.openai.com/codex/hooks/)。审核钩子和允许单次命令是不同的操作。请核对来源、用途和读写范围。组织禁止的操作需由管理员处理。

## 让终稿型号直接出现在会话里

在「数据与设置」中单独启用终稿提示，或双击 `Codex-Hook.cmd`，输入 T 安装、U 撤销“AMO · 终稿回执”。在 Codex 的 Hooks 设置里核对并信任这个 Stop 钩子。授权由用户在 Codex 内完成。单次入口也会在适用时提供此选项。

这项实验功能只在末尾有本轮 AMO 链接、响应 ID 能精确对应、且诊断流确认终稿时输出一行型号或冲突提示。只核对末尾链接，不保存正文，不触发模型续答。Codex 把 [Stop 的 systemMessage](https://developers.openai.com/codex/hooks/) 放在警告栏或事件流中，具体位置和可见性取决于客户端，图标本身不代表改道。若回执晚到、钩子未通过审核或客户端不展示该事件，查看详情可获取已入库的回执。

## 怎样确认成功

- **重启 Codex 接收回执**表示原图标已经配置，但当前桌面端早于设置启动。保存工作，完全退出桌面端和托盘进程，然后按平时的方式打开。只关闭聊天页、重启星鉴或切换会话不会让原进程继承新设置。
- **回执未接入**表示没有检测到当前星鉴数据目录下的回执进程。可用下方 status 命令核查登记和运行状态。若显示**回执入口异常**，请核对安装目录和启动器完整性。
- **待终稿回执**表示当前账户的回执进程正在运行，但生成页脚时尚无本轮可关联的型号。该状态本身不证明这次请求已经经过该进程。已结束回复仍可能因缺少可验证的终稿字段而显示**回报未捕获**。
- **步骤回报**来自当前轮次最近一条已完成请求。运行工具后可能还有其他请求，最后一条生成回复时用到的型号仍可能变化。
- **响应体**来自最终响应的 model 字段。AMO 根据当前会话、轮次、顺序和响应 ID 核对。**回报**来自明确的型号头或客户端记录的改道标识。两者不一致时会保留冲突。它们表明服务对外返回的标识，不能独立验证底层权重。
- **指纹**仅表示回复和参考样本的相似程度。型号请求、响应和指纹分开显示。没有服务回执时不会拿配置或指纹填充。
- **后端指纹**取自服务端明确给出的 `response.system_fingerprint`。只有同一响应 ID 下的终稿证据一致、字段格式通过校验时才进入记录。不同 ID 的工具步骤、用户正文、模型自述、请求配置与本地行为匹配都不会产生后端指纹。服务可以省略它。该值的变化可作为复测线索，不能独立证明权重更换或降级。参见[后端配置标识示例](https://api-docs.deepseek.com/zh-cn/api/create-chat-completion/)。
- 聊天里的链接文字在发送前生成。当前回复完成后的回执通常在下次后台扫描时出现，默认每 15 秒扫描一次。打开这条回复的详情看最终结果和告警。已经发出的文字不会自动更新。详见[证据和提醒](reply-reporting.md)。
- 若仍未捕获，检查普通图标设置是否已生效，或确认单次入口显示“回执入口已接入”，桌面端与 AMO 使用同一个用户和 Codex 数据目录，且本轮开始时监控已开启。旧记录、远程主机、没有响应 ID、缺失型号、传输格式改变、报文截断或无法确认终稿都会导致证据不足。入口只支持可识别的本机 Windows 桌面包与其捆绑的 CLI。已定制入口、连接远程 app-server 或仅装了命令行的用户请保留原启动方式。

## 后端指纹的变化记录

在「灰测实验室 → 复测队列 → 后端指纹」展开记录。参照 [DeepSeek Monitor Archive 的变化记录](https://deepseek-monitor-archive.pages.dev/data/fingerprints.json)，按时间对照每个请求与响应型号组合。每次从 A 变成 B，再回到 A，会显示两次变化。连续相同值只记录一次。首次记录作为对照起点，不计为变化。记录从本轮监测保留的最近 500 条有效范围内的主会话终稿回执读取，最多列出最近 20 个事件。缺值跳过，冲突或型号不明确不作对照。只表示两次可见观测的差别，无法精确定位后台切换时间。查看记录不会发题，回切也不会单独创建重复复测。

Codex 使用 [Responses](https://developers.openai.com/codex/config-reference/) 协议。[响应字段](https://developers.openai.com/api/reference/resources/responses/methods/create/)没有保证提供后端指纹。服务端型号可单独出现。没有可用指纹时无法从现有记录区分字段缺失、空值或不支持的格式。响应 ID、模型目录版本、文本匹配分数和本地哈希都不替代服务端指纹。

## 隐私和费用

回执采集不接管网络代理、不安装证书、不提取登录凭据，也不另发模型请求。Codex 自己的使用仍按账户规则计量。单独启用的主动复测会按对应渠道的规则消耗额度。回执模式只为本次启动的官方 app-server 设置诊断选项。原始诊断流可能包含本次进程多个会话的正文及其他敏感字段，只经本机匿名管道在内存中解析，AMO 不复制到文件、终端或外部服务。Codex 自身的数据保留由客户端控制。请勿手动把诊断流重定向到文件或设置全局跟踪。

AMO 暂存的关联数据只有本机带密钥的响应 ID 摘要、时间、通过校验的型号和可选后端指纹及终稿和冲突标记。15 分钟后拒绝使用，在下一次接收或后台定期检查时清理。已确认的型号、后端指纹与回复特征按 AMO 保留设置保存。关闭监控或回执采集将停止写入回执，单独关闭灰测识别仍可比对型号。要停止额外诊断，撤销普通图标设置或关闭监控，然后完全退出并重新打开桌面端。

## 检查与撤销

双击 `Codex-Receipts.cmd` 直接回车可查看配置，输入 R 撤销本项目的入口。撤销后已经启动的程序仍需完全退出重开。本地启动器文件会保留，供持有旧环境变量的进程直通官方程序。移动或卸载星鉴前请先撤销。若项目目录已丢失，请在 Windows 的用户环境变量中核对 `CODEX_CLI_PATH`，只有确认它指向上述星鉴目录中的 `Startrace.exe` 时才移除这一项。

也可在解压目录打开 PowerShell，运行以下检查。status 查看登记状态，check 在临时目录验证官方 CLI 直通。两者都不会调用模型，也不表示本轮已取得回执。要启用或撤销，请把 status 换成 enable 或 disable。

~~~powershell
.\.venv\Scripts\python.exe -I -B -X utf8 -m amo.receipt_setup status
.\.venv\Scripts\python.exe -I -B -X utf8 -m amo.receipt_setup check
.\amo.cmd monitor status
~~~

双击 `Codex-Hook.cmd` 可查看链接钩子状态，输入 I 安装、R 撤销本项目登记的钩子。切换安装目录前先撤销旧目录的钩子和登录启动项。需要停用监控或撤销当前账户的登录启动时，按需执行相应命令。

~~~powershell
.\amo.cmd monitor disable
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\windows-autostart.ps1 -Action Disable
~~~

参考 [Windows 原图标启动案例](https://github.com/openai/codex/issues/43162)、[按包系列获取已安装程序](https://learn.microsoft.com/en-us/windows/win32/api/appmodel/nf-appmodel-getpackagesbypackagefamily)、[Codex 回执字段需求](https://github.com/openai/codex/issues/47779)、[社区路由检查工具](https://github.com/darkdarkcocoa/codex-routing-detector#how-it-works)、[Codex 诊断日志过滤](https://github.com/openai/codex/blob/rust-v0.177.4/codex-rs/state/src/log_db.rs#L52-L84)和[官方改道处理](https://github.com/openai/codex/pull/12061)。
