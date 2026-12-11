# Codex 可见实验字段

当前允许一项产品实验观测。它回答“这个线程启动时是否加入 Daybreak 传播实验”。无论值为真还是假，均不能证明后端模型、模型权重、推理预算或账号分组发生变化。

|来源|字段|允许的值|AMO 输出|
|---|---|---|---|
|官方 app-server 通知 `thread/started`|`params.thread.daybreakProgramPropagationEnrolled`|JSON 布尔值|实验 `daybreak_program_propagation`，值为 `enrolled` 或 `not_enrolled`|

本机 `codex-cli 0.171.0-alpha.13.2` 在隔离的空 `CODEX_HOME` 下离线导出的稳定 schema 未包含此字段，`codex app-server generate-json-schema --experimental --out <目录>` 导出的 `v2/ThreadStartedNotification.json` 包含该可空布尔字段，文件 SHA-256 为 `EC18B4365A051380A707B778223298C23501E879695F92A334392043EC3AF2B5`。同时核对了 `ServerNotification.json` 中准确的 method 和 params 结构。官方源码注明旧服务端可能省略该字段，只有存档元数据时可为 null。[OpenAI 协议定义，固定修订](https://github.com/openai/codex/blob/9d1dc7f69ed9eea8120ce7e102953b71fafe36db/codex-rs/app-server-protocol/src/protocol/v2/thread_data.rs)

**字段可见范围。** 该字段见于已核实的实验协议。检查本机授权的历史主会话时未观察到这项通知。操作者也可以单独提供当时保存的通知，面板标明文件来源。协议结构核验仅能确认格式。查看[采集和导入说明](codex-rollouts.md)。

## 历史记录能否还原这个字段

已核对同一固定修订的 SQLite 迁移、冷读测试和 app-server 实现。迁移保存的是 `threads.daybreak_enabled`，冷读测试验证用户保存的选择仍可还原。[迁移 0054](https://github.com/openai/codex/blob/9d1dc7f69ed9eea8120ce7e102953b71fafe36db/codex-rs/state/migrations/0054_threads_daybreak_enabled.sql) · [本地线程存储测试](https://github.com/openai/codex/blob/9d1dc7f69ed9eea8120ce7e102953b71fafe36db/codex-rs/thread-store/src/local/daybreak_metadata_tests.rs)

在 `thread_from_stored_thread` 中，`daybreak_enabled` 取自存储，`daybreak_program_propagation_enrolled` 被明确设为 `None`。仅有存档时，即使用 `thread/read` 读取历史轮次也不能恢复此前的入组状态。同一 app-server 已加载线程时，`thread/read` 可用运行中的快照补充状态；此时的值只说明当前实例。重新启动或恢复会话后的值无法证明过去某次生成时的分组。此模块也不会查询、恢复或订阅会话。[历史映射](https://github.com/openai/codex/blob/9d1dc7f69ed9eea8120ce7e102953b71fafe36db/codex-rs/app-server/src/request_processors/thread_processor.rs#L7033-L7110) · [thread/read 的分支和运行中快照](https://github.com/openai/codex/blob/9d1dc7f69ed9eea8120ce7e102953b71fafe36db/codex-rs/app-server/src/request_processors/thread_processor.rs#L3388-L3544)

运行中快照直接从 `loaded_thread.daybreak_program_propagation_enrolled()` 取值。对该修订的 Rust 和 SQL 文件检索这个确切字段名，未在 state 或 thread-store 模块发现持久化实现。因此仅有本地状态库或普通 rollout 时，应显示“未观察到”。可靠的历史依据需要当时实际保留的、来源明确的专用通知。此项核对未打开用户数据库，其他版本的持久化行为需要另行验证。[运行中字段赋值](https://github.com/openai/codex/blob/9d1dc7f69ed9eea8120ce7e102953b71fafe36db/codex-rs/app-server/src/request_processors.rs#L646-L647)

## 调用约定

```python
from amo.rollout_fields import extract_rollout, valid_rollout_signal

# method 与 params 来自已分帧的官方通知。无观测时间时传 None。
signals = extract_rollout(method, params, observed_at)
```

解析器不搜索嵌套字典，不扫描文本。仅当 method 正确且该精确字段为布尔值时返回一条结果。每条结果仅含 `kind`、`experiment`、`value`、`source_field`、`observed_at`。当前 kind 为 `assignment`，来源标为 `thread/started.params.thread.daybreakProgramPropagationEnrolled`。其余输出标签都是固定常量。没有得到任何通用 rollout 阶段值，当前不会发出 `kind=rollout`。

缺失、null、字符串“false”和数字 0 均不产生观测。隐私字段、自由文本和所有其他参数都不复制到输出。通知本身未提供观测时刻时，保留 `observed_at=None`。禁止用文件修改时间、线程创建时间或导入时间代填。有时间时使用带明确时区的 RFC 3339 字符串并换算为 UTC，保留到微秒，时间无效则不接收。已归一化的字典可再用 `valid_rollout_signal` 校验，支持没有时间键的历史记录。

## 已核查且排除的候选

- `daybreakEnabled` 表示保存的产品选择。实验功能目录中的 `stage` 描述功能成熟度，`enabled` 与 `defaultEnabled` 描述配置。它们均不能作为实际实验分配。[实验功能协议](https://github.com/openai/codex/blob/9d1dc7f69ed9eea8120ce7e102953b71fafe36db/codex-rs/app-server-protocol/src/protocol/v2/experimental_feature.rs)
- 模型目录的工具、能力、访问计划和会话设置覆盖不标识生成某条回答时的实验组。后台实现支持某项试验或某个配置覆盖，并不会产生可归属于当前线程的公开观测。[模型元数据](https://github.com/openai/codex/blob/9d1dc7f69ed9eea8120ce7e102953b71fafe36db/codex-rs/protocol/src/openai_models.rs) · [设置覆盖实现测试](https://github.com/openai/codex/blob/9d1dc7f69ed9eea8120ce7e102953b71fafe36db/codex-rs/core/tests/suite/model_overrides.rs)
- 公开 Statsig 实现包含内部开关评估和曝光日志控制。本模块不会访问服务、读取缓存、配置、凭据或遥测。尚未核实可将 Statsig 评估直接映射为某条回复模型分组的公开 rollout 事件。[Statsig 评估实现](https://github.com/openai/codex/blob/9d1dc7f69ed9eea8120ce7e102953b71fafe36db/codex-rs/statsig/src/evaluations.rs)
- `rollout/compress` 是本地会话存储维护操作。未证实的 `experiment_assignment`、`rollout_stage`、通用 `cohort` 或 `variant` 字段均不在允许清单内。模型自述、工具结果和内部推理即使恰好包含同名字段也会忽略。[存储维护协议](https://github.com/openai/codex/blob/9d1dc7f69ed9eea8120ce7e102953b71fafe36db/codex-rs/app-server-protocol/src/protocol/v2/rollout.rs)

测试命令为 `python -m pytest -q tests/test_rollout_fields.py`。使用与 schema 对齐的合成通知，测试通过不代表曾在真实线程观测该实验。
