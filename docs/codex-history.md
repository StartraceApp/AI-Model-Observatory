# 指定范围的 Codex 历史导入

Windows 可用 `amo.cmd codex-history --days 30` 检查常规主会话。归档单独运行 `amo.cmd codex-history --days 30 --root "$env:USERPROFILE\.codex\archived_sessions"`。此目录也支持直接平铺的 rollout 文件。分别加 `--apply` 才写入。由代理创建的独立诊断任务走[专用判分](codex-tests.md)，不会自动混入主会话。

在 AMO 的 Python 环境中运行。以下路径均为示例。先选一种范围预览，确认计数和模型标签后，给同一命令加 `--apply` 才会写本地 AMO。工具不发模型请求、不启动持续观察、不修改 Codex 的会话文件、设置或观察游标。

```powershell
python -m amo.codex_history --file "D:\sessions\2026\01\16\rollout-example.jsonl"
python -m amo.codex_history --days 7
python -m amo.codex_history --days 7 --root "D:\sessions"
python -m amo.codex_history --days 7 --root "D:\sessions" --apply
```

`--file` 和 `--days` 必选其一。单文件也遵守来源、时间、保留期和隐私检查。批量模式默认在 `$CODEX_HOME/sessions` 查找，未设环境变量时用用户目录下的 `.codex/sessions`。可用 `--root` 直接指定 sessions 目录，例如 WSL 的 `/mnt/d/sessions`。只遍历 `YYYY/MM/DD/rollout-*.jsonl`，跳过遍历中遇到的符号链接和 Windows 目录联接，不查找账户文件或归档。

## 筛选边界

- 第一条完整记录必须为带会话 ID 的 `session_meta`。基于 [Codex 公开协议的来源字段](https://github.com/openai/codex/blob/main/codex-rs/protocol/src/protocol.rs)采用保守范围，仅接收明确的 `cli` 或 `vscode`。若另有 `thread_source`，须为 `user`。不根据文件名或客户端名称猜来源。子代理、来源不明、其他来源和带显式分叉标记的文件整份跳过，分叉后的独立新回复也会被略过。主会话中的协作事件仍可计为工具行为。
- 最近 N 天为每次启动时刻向前 N × 24 小时，使用带时区时间戳换算到 UTC，起止边界均包含。批量扫描可能读取较老目录中的记录，以识别持续多天的会话。目录日期、文件修改时间和当前对话列表不能替代轮次时间。预览与写入是两次独立快照，窗口会前移，新结束的轮次也可能加入。
- 轮次开始取同一 ID 首个有效的 `task_started` 或 `turn_context`，结束须有显式匹配 ID 的完成、取消或错误事件。起止均须在窗口与本机保留期内，结束不得早于开始，开始不得早于会话创建。单文件没有 N 天限制。保留天数为 0 时没有保留期下界。不会修改保留设置或清理既有记录。
- 读取截止打开文件时的长度，仅处理以换行结束的完整记录。第二个会话头之后停止。超过读取器行长上限、损坏或超出字段范围的记录可能使整轮跳过，后续可识别轮次仍可继续。末尾正在写入的行和未结束轮次留待下次运行。

## 写入、查重和隐私

预览不会初始化数据库。若已有 AMO 数据库，使用 SQLite 只读连接核对采集开关、保留期与重复记录。关闭总采集或 Codex 采集会阻止处理。写入还要求关闭原文保存和向量保存，事务内再次检查。工具不会替用户更改这些设置。

已选轮次复用现有解析器和本地入库流程。问题、最后回答及支持的工具输出仅在内存中用于提取允许的统计量。启用本地特征、推断或漂移时仍按对应开关处理。AMO 可保存统计特征、时间、工具名、用量、模型标签及伪名标识等，仍需保护数据库。历史记录标为 `import`，不自动批准作训练数据。此工具不会清除其他渠道过去保存的原文或向量。

重复运行会重新扫描所选文件，按轮次增量写入，便于补全追加内容或扩大窗口。一次运行内同一轮次 ID 只取首个有效终态。已有同会话、同轮次的实时记录或导入终态会跳过，已有导入中间态可由更新的终态补全。重新运行不会自动重算旧解析版本的终态。来源标记缺失且更换了会话和轮次标识的副本可能无法可靠关联。每轮单独提交，中途停止或发生错误时此前成功写入的记录保留，可重新预览后续跑。避免同时对相同范围启动多个导入或观察任务。

## 审计与排查

终端 JSON 只含操作模式、计数和经过限制的模型标签，不列路径、会话标识、提示词、回复、工具参数或报错原文。模型标签以待写入的合格轮次为分母。配置与报告分开统计，缺失或不适合显示的标签记为 `unavailable`。单凭配置、重路由报告或缺失标签均不能证明底层模型身份。

|字段|含义|
|---|---|
|`mode`|默认 `preview`，显式写入为 `apply`|
|`configured_models` / `reported_models`|配置标签、可见报告标签各自的计数|
|`counts.files` / `main_files`|检查文件数、通过主会话筛选的文件数|
|`eligible` / `written`|通过筛选与查重的终态数、实际写入数。预览写入恒为 0|
|`duplicates` / `unchanged`|预查重复、入库时判定无更新|
|`rollout_backfilled`|已存在的终态记录中，实际补齐灰测审计字段的行数。重复执行后为零|
|`fork` / `subagent` / `unknown_source`|整份跳过的文件数|
|`before_session` / `outside_or_invalid_time`|早于会话创建、超出有效时间范围或起止倒置|
|`unfinished_tail` / `unfinished_turns`|未完成的末行或轮次|
|`invalid_lines` / `oversized_lines` / `invalid_turns`|格式异常、行过长或轮次校验失败|
|`capture_disabled` / `privacy_settings_blocked`|采集暂停或原文、向量设置阻止写入|

其余计数按实际发生输出，未列出的可选计数视为 0。退出码 0 表示扫描结束，可能没有符合条件的轮次。退出码 2 表示参数、读取、策略、损坏记录或写入等需要检查，仍应核对 `written`。若只有 `failed`，修正路径和权限后重新预览核对剩余数量。预览能检查解析和当前查重条件，实际写入还受并发更新、数据库状态及本地分析可用性影响。

在项目目录用 `python -m pytest -q tests/test_codex_history.py` 运行合成夹具验证。测试不读取真实用户会话。
