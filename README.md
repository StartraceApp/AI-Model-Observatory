# <img src="web/public/amo-orbit.svg" width="36" alt=""> 星鉴 · Startrace

星鉴把你选择的模型、请求型号、服务端回执和行为指纹放在一起，方便逐条核对 Codex 回复。仓库更名为 [Startrace](https://github.com/StartraceApp/Startrace) 后，原有的 AMO 命令、数据目录和端口保持不变。

**[下载 Windows 版](https://github.com/StartraceApp/Startrace/releases/latest)** · 选择 `Startrace-Windows-v…zip`，完整解压后双击 **Install-AMO.cmd**。发行包已带面板和 34 款模型的指纹库。GitHub 自动生成的 Source code 是开发用源码。

- [模型体检站](docs/probes.md)支持一键全检和逐项检测。「数字指纹」默认用本机 Codex，选择模型即可自动发题、收答和评分。选择「其他网站」可测试自建或已获授权的聊天页。发题会消耗所选渠道的额度。
- [闭卷题库](docs/gray-lab.md)可每周从公开来源更新通用题，更新不调用模型。一键灰测可修改待测型号，每次使用一次 Codex 订阅。也可粘贴答案离线评分。
- 监控概览上的铃铛默认开启，点击切换静音。静音保留监测和记录，恢复后只提醒新事件。
- [数字指纹和分词器](docs/probes.md)使用内置的 [Dubias 参考库](docs/dubias.md)。手动粘贴数字可离线比对。另行授权后，新后端指纹或连续不符会触发 Codex 订阅复测，每组最多 15 次。
- [GitHub 自动更新](docs/updates.md)在设置里开启。发行包可自动升级，源码目录只检查版本，不覆盖本地编辑。

希望在回复结束后直接看到终稿型号时，可在回执入口选择安装「AMO · 终稿回执」并在 Codex 审核。该提示使用客户端的警告栏或事件流，显示位置取决于客户端。

Windows 用户请先看[快速开始](#windows-快速开始)。监控、提醒和启动方式都能在「数据与设置」中调整。[响应型号与安装说明](docs/observed-codex.md) · [回复旁链接的安装与撤销](docs/codex-hook.md)

**当前优先测试 Codex 桌面模型。** 双击 Start.cmd 打开实时页，在 Codex 专区切换日常任务与主动诊断成绩。双击 Codex-Study.cmd 可查看只读汇总。桌面测试无需安装浏览器扩展。参见[测试与评分](docs/codex-tests.md)、[历史主会话导入](docs/codex-history.md)和[统计口径](docs/codex-study.md)。

在「Codex 模型观测 → 灰测线索」查看同配置跨周行为对照、客户端明确报告的产品实验分配，以及相邻轮次的上下文压缩兼容标识。命令行可运行 `amo.cmd codex-rollouts`。单账号的证据适用于本机可见范围。[使用说明](docs/codex-rollouts.md)

「Codex 模型观测 → 后台监控」显示日常主会话积累的指纹、后台心跳和告警依据。开启后可以关闭面板，采集由 AMO 本地服务继续执行。`amo.cmd monitor status` 查看状态，`amo.cmd monitor disable` 暂停。[后台使用说明](docs/background-monitor.md) · [Windows 登录启动与提醒](docs/windows-monitor.md)

本地观测 ChatGPT 和 Codex 的可见模型信息，提取回复特征，评估行为归因、能力和统计变化。默认采用 CPU，界面将用户选择、客户端配置、服务端报告、独立推断和诊断成绩分别呈现。

**当前版本为可运行的研究预览。** Chrome 和 Edge 已通过受控端到端回放，Codex 已完成选定真会话导入。真实 ChatGPT 自动观测仍待适用授权。当前没有通过独立验证的 ChatGPT 或 Codex 闭源模型分类器。首次运行显示证据不足属于正常结果。

## Windows 快速开始

1. 将 Windows 发行包解压到固定目录，双击 **Install-AMO.cmd**。首次安装需要联网下载依赖。安装器会查找 uv 或 Python 3.12。都没有时，可按提示同意用 Windows 包管理器安装 uv 并继续。电脑没有 WinGet 时，请先按 [uv 官方说明](https://docs.astral.sh/uv/getting-started/installation/) 安装 uv。
2. 默认浏览器会自动连接。在首页点 **一键启用**，即可开启本机监控、登录启动、异常重启、指纹、灰测线索、变化提醒和 Codex 接入。也可以先跳过，稍后在「数据与设置」一键补齐。日常监控不消耗模型额度。
3. 星鉴创建钩子后会弹出指引。在 Codex 的 **设置 → 钩子 → 用户配置** 中，只核对星鉴的回复指标和终稿回执。已信任的项目无需再操作。回到星鉴点 **检查授权**，可分别查看授权记录和最近的回复是否带有指标。若刚更改型号回执启动入口，按提示重启 Codex。CLI 用户可输入 `/hooks`。详见[授权指引](docs/codex-hook.md)。

4. 在 Codex 开始一轮新对话。等这轮回复完成后回到星鉴查看首条记录。只有后台采集开启后开始并完成的轮次才会自动记录。

以后双击 **Start.cmd** 即可重新连接。若默认浏览器没有自动打开，可用 **Pair.cmd** 手动配对。

若新接入后 Codex 提示「连接中断」，打开星鉴「数据与设置 → 启动与接入 → 恢复 Codex 默认启动」，保存工作后重启 Codex。面板打不开时可用 **Codex-Receipts.cmd** 输入 R。只撤销星鉴登记的回执入口，保留监控和历史。详见[接入检查](docs/observed-codex.md)。

「数据与设置」顶部可查监控、回执和自动复测状态。默认仅在本机评分，保存特征和指标，详细记录保留 90 天。自动复测与远程复核默认关闭。发起体检或远程复核会用对应渠道的额度。静音不会停止监控或自动复测。

**从源码安装**也可双击 **Install-AMO.cmd**。构建面板另需 Node.js 22.23 和 pnpm 12。需要同时构建浏览器扩展的开发者可用 uv 和下面的命令。

~~~powershell
.\amo.cmd install
.\amo.cmd open
.\amo.cmd doctor
~~~

- Stop.cmd 停止本机 Web 服务。Status.cmd 查看状态。Doctor.cmd 检查数据库、构建产物和设置。
- Watch-Codex.cmd 独立运行只读观察器。按 Ctrl+C 停止。默认跟踪启动后新建及先前由同版观察器跟踪的会话。
- Windows 数据目录为当前用户 LocalAppData 下的 AMO。可用 AMO_HOME 指定独立目录。Windows 与 WSL 应分别使用本地数据库。
- Windows 登录启动及本机提醒登记由 scripts/windows-autostart.ps1 管理，参数为 Status、Enable 或 Disable。登录后本地服务会按已保存的开关恢复后台监控。已安装登录启动项时，维护后可用 [Start 恢复后台](docs/windows-monitor.md#维护后恢复后台)，让 Windows 从原快捷方式启动。
- WSL Ubuntu 见 [安装和实测说明](docs/wsl.md)。使用 bash amo.sh install 和 bash amo.sh start。Windows 与 WSL 同时运行时应分配不同端口。

## 连接数据

Windows 可双击 **Check-ChatGPT.cmd** 做一次限时现场核查，或双击 **Import-ChatGPT.cmd** 预览并导入官方导出 ZIP。两者均不会发送模型请求。面板「指纹分析」可查看全库覆盖和最近 24 小时在线字段。详见[网页验收](docs/live-check.md)、[指纹库与样本来源](docs/fingerprint-library.md)、[新增开放集试验](docs/open-set-next.md)和[持续路由检测](docs/routing.md)。

1. **Codex** 可用观察器，或用下方命令点选已有会话。配置名称只表示客户端配置，存在明确路由报告时另行记录。
2. **ChatGPT 离线** 可选官方导出中的 conversations.json，或逐行符合事件协议的 JSONL。离线数据缺失的流式时间保持未知。
3. **浏览器扩展** 在 Chrome 或 Edge 扩展管理页加载已解压的 extension/dist，重新生成独立配对码。仅在确认适用授权的环境开启自动采集。问题分析需单独勾选，数据库默认不保存问答原文。详见[扩展说明](extension/README.md)。
4. **训练** 在面板审核完成回复，导出训练特征，执行分组训练和独立评估。研究数据与本机线上画像隔离。
5. **能力诊断** 在设置中启用后手动提交题目。受控本地自动执行需额外确认预算。详见[诊断说明](docs/diagnostics.md)。

~~~powershell
.\amo.cmd codex-import "D:\选定目录\rollout-example.jsonl"
.\amo.cmd import "D:\选定目录\conversations.json"
.\amo.cmd export observations.parquet
.\amo.cmd training-data approved.jsonl --client chatgpt
.\amo.cmd train approved.jsonl --client chatgpt --freeze-only
.\amo.cmd evaluate --client chatgpt --version VERSION
~~~

替换示例路径和训练版本。样本不足时训练会明确拒绝。可用 .venv\Scripts\python.exe -m amo.ml activate VERSION --client chatgpt 切换已审阅版本。模型、客户端和推理设置需分别检查覆盖。若标识直接来自服务端，分类评估反映与报告标签的一致程度。

## 本地交付包

在 dist 下可找到包含构建产物的源码包、可解压加载的扩展包以及 SHA256SUMS.txt。源码包不含运行时、依赖、用户数据库或模型权重。开发仓库可用项目 Python 执行 python -m experiments.verify 复验，再用 python scripts/package.py 重新打包。打包会读取 Git 跟踪清单，解压到临时目录验证服务和扩展。

## 运维

~~~powershell
.\amo.cmd status
.\amo.cmd restart
.\amo.cmd revoke
.\amo.cmd backup backup.sqlite3
.\amo.cmd stop
.\amo.cmd restore backup.sqlite3 --confirm
.\amo.cmd test
pnpm --dir web test
pnpm --dir extension test
.venv\Scripts\python.exe extension\tests\backend.py
~~~

数据库迁移随启动执行。备份命令仅覆盖数据库，另行保存运行目录下的 models 目录以便恢复训练产物。升级前停止观察器并备份，重新安装锁定依赖、重建扩展、在浏览器重新加载，再执行 doctor 和回放。发现格式变化时记录解析缺口，先用脱敏样本补回归测试，再发布适配器。当前采用本地版本更新。

基础安装使用 uv.lock 和两个 pnpm-lock.yaml。完整研究依赖可用 uv sync --locked --extra experiments --extra semantic 安装。设置 AMO_ENCODER_DIR 指向兼容的本地 ONNX 模型目录后重启服务。默认关闭语义向量持久化。中文语义归因需要适合中文的编码器和独立校准。

## 文档与证据

- [项目验收与未验证事项](docs/acceptance.md)
- [研究来源、实现核查与许可](docs/research.md)
- [训练、评估和复现实验](docs/ml.md)
- [变化检测及误报校准](docs/drift.md)
- [隐私、权限与删除](docs/privacy.md)
- [双浏览器验证](experiments/browser/README.md)
- [后续开发交接](docs/handoff.md)
