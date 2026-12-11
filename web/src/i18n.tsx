import {
  createContext,
  useContext,
  useEffect,
  useState,
  type ReactNode,
} from "react";

import { monitorCopy } from "./monitor-copy";
// Chinese interface copy is the source key. Keep model IDs, prompts and evidence outside this catalog.
const english = {
  ...monitorCopy,
  灰测线索: "Rollout evidence",
  "检测 Codex 灰测线索": "Detect Codex rollout evidence",
  "Codex 灰测线索检测已暂停。": "Codex rollout detection is paused.",
  刷新线索: "Refresh evidence",
  "实验分配只对应日志中命名的产品功能。压缩兼容标识、行为变化和响应速度都不能单独证明账号进入模型灰测或后端已切换。":
    "An assignment applies only to the product feature named in the log. Compaction markers, behavior changes and response speed alone cannot establish model rollout enrollment or a backend switch.",
  "正在读取灰测线索…": "Loading rollout evidence…",
  "未能刷新灰测线索，已有快照可能过期。":
    "Could not refresh rollout evidence. The previous snapshot may be stale.",
  已记录显式分配变更: "Explicit assignment change recorded",
  已记录显式实验线索: "Explicit experiment evidence recorded",
  模型灰测证据不足: "Insufficient evidence of a model rollout",
  "无法从这些记录判定账号是否参与底层模型灰测。":
    "These records cannot determine whether this account participates in a rollout of the underlying model.",
  轮次中的产品实验: "Product experiments in observed turns",
  同配置跨周行为对照: "Behavior across weeks under the same configuration",
  观测到同配置行为分布变化:
    "Behavior distributions differed under the same configuration",
  未检出同配置行为分布变化:
    "No behavior distribution difference detected under the same configuration",
  跨周对照证据不足: "Insufficient evidence for a weekly comparison",
  "采集期间数据有更新，请刷新后再看本周结果。":
    "Records changed during collection. Refresh to see this week’s results.",
  "已检验周的样本发生变动。本周不再计算新的检验结论。":
    "Samples for a previously tested week changed. No new conclusion is computed for that week.",
  "线程数包含各窗口的可用样本，每个线程至多贡献一次。组数只计满足样本量和检验预算的匹配组。差异值得进一步核对，未检出差异也不能排除灰测。":
    "Thread counts include available samples, with each thread contributing at most once. Tested groups meet both sample size and testing budget requirements. A difference warrants further investigation. Finding no difference does not rule out a rollout.",
  "窗口采用 UTC 周一零点作为边界，包含起点，不含终点。":
    "Windows use Monday 00:00 UTC boundaries. Each start is inclusive and each end is exclusive.",
  前一窗口独立线程: "Distinct threads in the earlier window",
  后一窗口独立线程: "Distinct threads in the later window",
  满足可比条件的组: "Comparable groups tested",
  检出差异的组: "Groups with a detected difference",
  "Daybreak 线程通知": "Daybreak thread notifications",
  "操作者提供的通知仅描述 Daybreak 功能登记，按主线程汇总。线程证据不增加显式轮次数，也不能用于判定模型灰测。":
    "Operator-supplied notifications describe Daybreak feature enrollment only and are grouped by main thread. They do not add to turns with explicit evidence or establish enrollment in a model rollout.",
  有通知的线程: "Threads with notifications",
  出现已登记值: "Threads observed enrolled",
  出现未登记值: "Threads observed not enrolled",
  两种值均出现: "Threads with both values",
  "同一线程可出现在两个登记计数中。缺少时间证据时无法判定状态转换。":
    "A thread can occur in both enrollment counts. Without timing evidence, a transition cannot be inferred.",
  "没有符合范围的完整轮次。": "No eligible completed turns were found.",
  "现有轮次缺少可审核的字段记录。":
    "The available turns lack experiment-field coverage.",
  "已检查范围内未发现显式线索，仍可能存在不可见的分配。":
    "The parser found no explicit evidence in the inspected turns. Unreported assignments remain possible.",
  "这里记录客户端可见的值和事件，无法判定服务端实验的影响范围。":
    "These are client-visible values and events. They do not establish the scope or impact of a server-side experiment.",
  完整轮次: "Completed turns",
  "已检查 / 符合范围": "Parser-inspected / eligible",
  有显式线索的轮次: "Turns with explicit evidence",
  分配变更次数: "Assignment changes",
  可检查范围起点: "Earliest parser coverage",
  最早显式线索: "Earliest explicit evidence",
  按时间查看显式证据: "Explicit evidence timeline",
  "按最近观测优先排列，最多展示 200 条。仅在同会话、版本、配置和强度可比且时间有严格先后时记录分配变更。":
    "Up to 200 observations, newest first. A change requires strictly ordered timestamps in the same chat with comparable client version, configuration and effort.",
  分配值发生变化: "Assignment changed",
  观测到分配值: "Assignment observed",
  明确的发布事件: "Explicit rollout event",
  线索类型: "Evidence type",
  实验标识: "Experiment ID",
  上下文压缩兼容配置标识: "Context compaction compatibility marker",
  "比较同一会话内相邻可比轮次的 model_info.comp_hash。仅展示本机可比的 12 位摘要。此标识反映上下文压缩配置的兼容性，无法据此推断实验分组或模型身份。":
    "Compares model_info.comp_hash for comparable adjacent turns in the same chat. The 12-character digests are comparable only on this installation. The marker describes context compaction compatibility and cannot establish an experiment assignment or model identity.",
  已检查兼容标识的轮次: "Turns inspected for the marker",
  带兼容标识的轮次: "Turns with the marker",
  可比相邻轮次对: "Comparable adjacent pairs",
  兼容标识变化次数: "Marker changes",
  兼容标识变化明细: "Compatibility marker changes",
  先前摘要: "Previous digest",
  当前摘要: "Current digest",
  "没有可比较的相邻轮次，兼容标识变化未知。":
    "No comparable adjacent turns. Marker changes are unknown.",
  "当前快照没有兼容标识变化明细。":
    "No compatibility marker changes in this snapshot.",
  先前值: "Previous value",
  观测值: "Observed value",
  来源字段: "Source field",
  辅助观察: "Supporting observations",
  疑似行为变化轮次: "Turns with a suspected behavioral change",
  报告标识切换轮次: "Turns with a reported ID change",
  "这些计数覆盖同一完整轮次范围，可与实验字段互不重叠，不计入显式分配变更。":
    "These counts cover the same completed turns. They can occur independently of experiment fields and do not count as explicit assignment changes.",
  证据范围与限制: "Scope and limitations",
  "仅观察客户端可见字段。": "Only client-visible fields are observed.",
  "缺少分配记录无法证明属于对照组。":
    "A missing assignment does not establish control-group membership.",
  "行为异常无法确认实验分配。":
    "A behavioral anomaly does not confirm an experiment assignment.",
  "部分轮次未由支持实验字段的解析器检查。":
    "Some turns were not inspected by a parser that supports experiment fields.",
  "部分记录缺少可比较的上下文。": "Some records lack comparable context.",
  "部分记录无法确定先后顺序。":
    "Some observations cannot be ordered unambiguously.",
  "当前列表仅显示部分证据。": "Only part of the evidence list is shown.",
  "暂无完整的 Codex 任务记录。授权导入或开启只读采集后，按配置比较。":
    "No completed Codex tasks yet. Import authorized sessions or enable read-only collection to compare configurations.",
  "仅比较去重后的完整任务。日志中的测试计数来自日常工作，任务难度和工具权限可能不同。":
    "Only distinct completed tasks are compared. Test counts come from everyday work. Task difficulty and tool permissions may vary.",
  按配置比较: "Compare configurations",
  客户端版本: "Client version",
  "任务 / 对话": "Tasks / chats",
  "有报告 / 重路由": "Reported / rerouted",
  "推理 / 输出": "Reasoning / output",
  "token 中位数": "Median tokens",
  缓存输入占比: "Cached input share",
  "调用 / 失败": "Tool calls / failures",
  "测试通过 / 失败": "Tests passed / failed",
  "重路由按有记录的任务计数，旧日志参考请求和解析标识差异。缓存占比按有效输入量加权。破折号表示缺少数据。":
    "Reroutes count tasks with recorded changes. Older logs use differences between requested and resolved IDs. Cache share is weighted by valid input volume. A dash indicates missing data.",
  "子代理 / 混合配置": "Subagent / mixed config",
  观测任务数: "Tasks observed",
  有子代理参与: "Subagent activity observed",
  同一任务包含多种配置: "Multiple configurations in one task",
  "命令、文件改动与测试明细": "Commands, file changes and tests",
  "工具可能含嵌套调用。改动后测试仅表示同一任务内的先后顺序。重复运行可重复计数，不能据此推断任务成功率。":
    "Tool records may include nested calls. Post-change tests reflect ordering within the task. Repeated runs can count more than once, so these counts cannot establish a task success rate.",
  "命令 / 失败": "Commands / failed",
  文件改动事件: "File change events",
  "改动后通过 / 失败": "After changes, passed / failed",
  重路由事件: "Reroute events",
  有结果的调用: "Calls with known outcomes",
  "桌面测试的配置来自日志，手动诊断的目标由测试者填写。请在同一题库版本、维度、难度和分区内比较。成绩只描述受测请求，无法确认先前任务的后端。":
    "Desktop tests use the configuration recorded in the log. Manual tests use the target entered by the tester. Compare scores within the same question bank version, skill, difficulty and split. Results describe the tested requests and cannot identify the backend for earlier tasks.",
  逐题用量与耗时: "Usage and timing by item",
  "显示最近写入的至多 100 条桌面测试记录。耗时单位为毫秒。隐藏用例仅适用于编程题，破折号表示缺失或不适用。":
    "Up to 100 recently recorded desktop tests. Times are in milliseconds. Hidden tests apply to coding items only. A dash means missing or not applicable.",
  隐藏用例: "Hidden tests",
  "通过 / 总数": "Passed / total",
  "首内容 / 总耗时": "First content / total",
  已评分: "Graded",
  输出格式无效: "Invalid output",
  需要隔离评分: "Sandbox required",
  隔离评分不可用: "Sandbox unavailable",
  评分超时: "Grading timed out",
  主动诊断成绩: "Active diagnostic scores",
  题库版本: "Question bank version",
  有效题数: "Distinct scored items",
  平均得分: "Mean score",
  "重复 / 未评分": "Repeats / unscored",
  缺题目标识: "Missing item ID",
  "暂无 Codex 诊断记录。打开诊断页不会发送模型请求。":
    "No Codex diagnostics yet. Opening diagnostics sends no model requests.",
  "Codex 模型观测": "Codex model monitor",
  "独立汇总 Codex 记录，排除回放，不受下方筛选影响。":
    "Includes Codex records across the database, excluding replays. The filters below do not apply here.",
  "打开 Codex 诊断 →": "Open Codex diagnostics →",
  "无法更新 Codex 汇总，已有数据可能过期。":
    "Could not refresh the Codex summary. Previously loaded data may be stale.",
  重新读取: "Retry",
  "正在读取 Codex 记录…": "Loading Codex records…",
  最近更新的任务: "Last updated task",
  "仅有中间记录 {n} 项": "Partial records only · {n}",
  独立报告标识: "Separately reported ID",
  未观测到报告: "No report observed",
  "配置仅表示客户端设置。报告取自单独的日志字段，两者都不能证明底层模型身份。":
    "The configuration reflects client settings. The report comes from separate log fields. Neither proves the underlying model identity.",
  比较内容: "Comparison",
  日常任务: "Everyday tasks",
  "{n} 组": "Groups: {n}",
  诊断客户端: "Diagnostic client",
  网页采集核查: "Web capture check",
  核查最近24小时: "Check the last 24 hours",
  "仅统计扩展声明的在线观测。排除导入和回放，仍需对照真实页面。":
    "Only observations marked live by the collector. Imports and replays are excluded. Check against the actual page.",
  "没有在线样本，网页链路待验证。":
    "No live observations. Web capture remains unverified.",
  在线消息: "Live messages",
  流与页面关联: "Stream and page joined",
  流中有模型报告: "Model reported in stream",
  完整关联且计时有序: "Final, directly matched, reported and timed",
  存有原文: "With stored text",
  脱敏字段与缺口: "Redacted field coverage and gaps",
  核查失败: "Check failed",
  同一对话的连续证据: "Consecutive evidence in this chat",
  "按时间列出最近至多 12 条同条件回复。百分比是文本分类器分配给报告标签的已知类概率。同一对话内的回复相互关联，仅供核查。":
    "Up to 12 consecutive matched replies, in time order. Percentages are the text classifier’s closed-set probabilities for the reported label. Replies in one chat are dependent and shown for review only.",
  仅供描述性研究: "Descriptive research only",
  全库指纹覆盖: "Fingerprint inventory",
  "只统计完整回复，排除回放。候选数按已审核且有报告标签的特征记录计算，训练前还需去重和分组。":
    "Completed replies only, excluding replays. Candidates have reviewed features and a reported label. Deduplication and grouping still apply.",
  未收到完整样本: "No complete samples yet",
  仅客户端配置: "Client configuration only",
  仅页面标识: "DOM only",
  仅用户选择: "User selection only",
  无标签: "Unlabelled",
  来源与设置: "Source and settings",
  标签依据: "Label evidence",
  "回复 / 对话": "Replies / chats",
  "候选 / 隔离": "Candidates / quarantined",
  独立公开参考库: "Separate public reference library",
  整类留出: "Held out",
  读取指纹库失败: "Could not load the fingerprint inventory",
  持续路由变化: "Sustained routing change",
  "疑似变化，待核查": "Possible shift, review needed",
  已回到参考范围: "Back within reference range",
  "行为变化不能证明后端切换。仅使用完整回复的独立文本评分，每组比较使用不同对话。":
    "Behavioral changes cannot establish a backend switch. Each comparison uses independent text scores from completed replies in distinct chats.",
  "参照 / 近期支持": "Reference / recent support",
  "序贯证据 / 告警阈值": "Sequential evidence / alert threshold",
  候选方向: "Candidate direction",
  尚未训练: "Untrained",
  回复过短: "Reply too short",
  "沿用完整回复校准，前缀表现待验证":
    "Calibrated on full replies. Prefix accuracy is unverified.",
  已按当前前缀长度校准: "Calibrated for this prefix length",
  完整回复校准: "Calibrated on full replies",
  本地模型: "Local model",
  实时采集: "Live",
  历史导入: "Imported",
  受控回放: "Replay",
  受控实验: "Controlled test",
  符合画像: "Known profile",
  未知来源: "Unknown source",
  证据不足: "Insufficient evidence",
  待核查: "Needs review",
  生成中: "Streaming",
  已完成: "Complete",
  已取消: "Cancelled",
  出错: "Error",
  报告标识切换: "Reported model changed",
  同条回复标识更新: "Report revised on the same reply",
  首次观测标识: "New reported identifier",
  页面与报告不同: "Page and report differ",
  报告字段不同: "Report fields differ",
  选择与报告标识不同: "Selected and reported IDs differ",
  标识一致: "Matching IDs",
  无法比较: "Unavailable",
  统计变化: "Statistical change",
  已审核: "Approved",
  待审核: "Pending review",
  已隔离: "Quarantined",
  实时观测: "Live monitor",
  会话时间线: "Timeline",
  指纹分析: "Fingerprints",
  能力诊断: "Diagnostics",
  性能与漂移: "Performance and drift",
  事件中心: "Events",
  数据与设置: "Data and settings",
  连接本地观测台: "Connect to your observatory",
  在项目终端运行: "In the project terminal, run",
  "获取五分钟内有效的一次性配对码。":
    "for a single-use pairing code valid for five minutes.",
  配对码: "Pairing code",
  连接观测台: "Connect",
  独立行为归因: "Independent behavioral attribution",
  已登记类别内的条件概率: "Probabilities conditional on registered classes",
  "当前没有适用的已校准结果。": "No calibrated result applies to this reply.",
  观测时间: "Observed",
  "客户端 / 来源": "Client / source",
  报告标识: "Reported ID",
  行为归因: "Behavioral attribution",
  首内容: "First content",
  总耗时: "Total time",
  状态: "Status",
  "当前筛选范围内没有回复。可从终端导入会话，或在获得授权后连接采集器。":
    "No replies match these filters. Import a conversation from the terminal or connect an authorized collector.",
  回复证据: "Reply evidence",
  "关闭 ×": "Close ×",
  用户选择: "User selection",
  服务端报告: "Server report",
  客户端配置: "Client configuration",
  标识比较: "ID comparison",
  样本与审核: "Sample review",
  审核纳入候选: "Approve as a candidate",
  隔离: "Quarantine",
  冻结同层基线: "Freeze this group’s baseline",
  可见元数据: "Visible metadata",
  时间观测: "Timing",
  工具顺序: "Tool sequence",
  漂移证据: "Drift evidence",
  分类依据: "Classification evidence",
  流式前缀判断: "Streaming prefix estimates",
  行为特征: "Behavioral features",
  画像编号: "Profile ID",
  "删除这条回复并移除相关画像基线？":
    "Delete this reply and its associated profile baselines?",
  删除记录: "Delete record",
  数学: "Math",
  逻辑: "Logic",
  编程: "Coding",
  指令遵循: "Instruction following",
  长上下文: "Long context",
  规划: "Planning",
  鲁棒性: "Robustness",
  工具: "Tools",
  手动能力诊断: "Manual diagnostics",
  "每题由你在目标客户端提交一次，可能消耗该客户端额度。成绩对应本次测试。编程题需要命令行隔离评分。":
    "Submit each item once in the target client. This may use its quota. Scores describe this test only. Grade coding items in the isolated command-line runner.",
  能力维度: "Skill",
  数据分区: "Dataset split",
  训练: "Training",
  验证: "Validation",
  验收: "Acceptance",
  难度: "Difficulty",
  种子: "Seed",
  变体: "Variant",
  生成题目: "Generate item",
  "主动诊断已关闭，可在「数据与设置」启用。":
    "Active diagnostics are off. Enable them in Data and settings.",
  请求预算: "Request budget",
  本次模型及设置标识: "Model and settings for this run",
  "可见推理 token（选填）": "Reported reasoning tokens (optional)",
  粘贴本次回答: "Paste the reply for this test",
  评分: "Score",
  建议下一题难度: "Suggested next difficulty",
  本地评分: "Score locally",
  验证题监控: "Validation monitoring",
  "按客户端、配置、维度、难度和题库版本分组。同一种子的重复作答仅保留首次有效观测参与变化检测。冻结前请核对该组历史验证成绩处于稳定期。":
    "Results are grouped by client, configuration, skill, difficulty and item bank version. Change detection uses the first valid result per seed. Check that historical validation scores were stable before freezing a baseline.",
  出现变化: "Change detected",
  监控中: "Monitoring",
  "确认该组历史验证样本适合作为稳定基线？":
    "Use this group’s historical validation samples as a stable baseline?",
  已冻结并校准: "Baseline frozen and calibrated",
  "已冻结，独立校准窗口不足":
    "Baseline frozen. More independent windows are needed for calibration.",
  审核并冻结该组基线: "Review and freeze this baseline",
  接收观测事件: "Receive observations",
  "允许 Codex 只读采集": "Allow read-only Codex collection",
  提取行为特征: "Extract behavioral features",
  运行本地分类器: "Run the local classifier",
  检测分布漂移: "Detect distribution drift",
  启用主动诊断: "Enable active diagnostics",
  保存语义向量: "Store semantic vectors",
  保存过滤后的问答原文: "Store filtered prompt and reply text",
  "基线已冻结，校准证据不足。":
    "Baseline frozen. Calibration needs more evidence.",
  已保存: "Saved",
  "正在连接本地服务…": "Connecting to the local service…",
  本地实例: "Local instance",
  实时连接: "Connected",
  等待重连: "Reconnecting",
  模型观测台: "Model observatory",
  浅色模式: "Light mode",
  深色模式: "Dark mode",
  关闭: "Close",
  客户端: "Client",
  全部客户端: "All clients",
  来源: "Source",
  全部来源: "All sources",
  筛选报告或配置标识: "Filter reported or configured ID",
  观测回复: "Replies observed",
  正在生成: "Streaming",
  最近回复: "Latest reply",
  推理强度: "Reasoning effort",
  首内容延迟: "Time to first content",
  可见推理耗时: "Reported reasoning time",
  "输入 / 缓存 token": "Input / cached tokens",
  "输出 / 推理 token": "Output / reasoning tokens",
  上下文压缩: "Context compactions",
  主窗口已用额度: "Primary quota used",
  "可验证测试通过 / 失败": "Verified tests passed / failed",
  工具调用: "Tool calls",
  行为偏移: "Behavioral drift",
  "查看完整证据 →": "View full evidence →",
  等待第一条观测: "Waiting for the first observation",
  近期能力测试: "Latest capability test",
  未评分: "Unscored",
  尚无可用成绩: "No scores yet",
  "查看能力诊断 →": "View diagnostics →",
  近期回复: "Recent replies",
  回复记录: "Reply history",
  "查看公开历史实验 · AlpacaEval": "Public benchmark results · AlpacaEval",
  "以下结果来自五组公开历史输出。四个来源参与登记，另一个来源用于未知类别测试。当前 ChatGPT 和 Codex 的归因能力仍需各自验证。":
    "These results use five groups of historical public outputs. Four sources were registered and one was held out for unknown-source testing. Current ChatGPT and Codex attribution each require separate validation.",
  冻结基线: "Frozen baselines",
  恢复为新版本: "Restore as a new version",
  "可在完整回复的证据页审核样本并冻结基线。":
    "Open a completed reply to review its evidence and freeze a baseline.",
  观测事件: "Observed events",
  "当前页关联的最近 500 条事件范围":
    "Events linked to this page, drawn from the latest 500 events",
  没有匹配的事件: "No matching events",
  本地采集与隐私: "Local collection and privacy",
  "后续问答将以过滤后的原文保存在本机。确认启用？":
    "Store filtered text from future prompts and replies on this device?",
  "详细记录保留天数，0 为长期保留":
    "Days to retain detailed records (0 keeps them indefinitely)",
  "立即按新的保留期清理过期记录？":
    "Apply the new retention period and remove expired records now?",
  "原文开关只影响后续写入。删除独立备份及训练产物需在本机另行处理。":
    "The text setting applies to future writes. Remove separate backups and trained models locally.",
  导出观测记录: "Export observations",
  "使用观测页筛选条件，覆盖全部分页。包含特征和证据，省略问答原文。":
    "Export all pages matching the monitor filters. Files include features and evidence. Prompt and reply text is omitted.",
  实例管理: "Instance management",
  "运行 amo doctor 查看安装状态，运行 amo pair 配对扩展。":
    "Run amo doctor to check the installation and amo pair to pair the extension.",
  退出本机面板: "Sign out of this dashboard",
  "清空所有观测、诊断、基线和采集进度。输入 CLEAR 确认":
    "Type CLEAR to delete all observations, diagnostics, baselines and collection progress.",
  清空观测数据库: "Clear observation database",
  上一页: "Previous",
  下一页: "Next",
  当前样本缺少所需观测: "The current sample lacks the required observations.",
  "报告标识覆盖 · 回复数": "Replies by reported ID",
  "行为归因与报告对照 · 横轴为推断":
    "Reported and inferred IDs · predictions on the horizontal axis",
  "已登记类别最高条件概率 · 回复数":
    "Replies by highest conditional probability",
  "推理设置覆盖 · 回复数": "Replies by reasoning setting",
  "响应时间 · 秒": "Response time · seconds",
  "可见输出速度 · 字符 / 秒": "Visible output · characters per second",
  首内容至结束: "First content to finish",
  行为偏移分数: "Behavioral drift score",
  偏移: "Drift",
  "网络耗时与首内容延迟 · 毫秒": "Network time and first content latency · ms",
  网络: "Network",
  "每日隔离比例 · UTC，%": "Daily quarantine rate · UTC, %",
  "Token 使用 · 客户端报告": "Client-reported token usage",
  输入: "Input",
  缓存: "Cached",
  输出: "Output",
  能力画像: "Capability profile",
  目标: "Target",
  八维平均成绩: "Mean scores across eight skills",
  "逐题成绩 · 按测试时间": "Item scores over time",
  独立评估: "Independent evaluation",
  "读取评估报告失败。": "Could not load the evaluation reports.",
  "当前实例尚无已启用的分类器报告。训练并校准后可查看独立测试混淆矩阵。":
    "No active classifier reports are available. Train and calibrate a classifier to see its held-out confusion matrix.",
  方案: "Method",
  "融合方案含报告元数据。": "The combined method uses reported metadata.",
  "独立行为分类。": "Classification uses behavioral evidence.",
  "以下闭集成绩按登记标签计算，包含拒识前预测。":
    "Closed-set scores use registered labels and predictions before abstention.",
  已知测试样本: "Known test samples",
  准确率: "Accuracy",
  校准误差: "Calibration error",
  未知样本: "Unknown samples",
  未知召回: "Unknown recall",
  误拒为未知: "False unknown rate",
  分类覆盖: "Coverage",
  "独立测试混淆矩阵 · 行为登记标签，列为预测":
    "Held-out confusion matrix · registered labels in rows, predictions in columns",
  "算法比较、前缀表现和逐类指标":
    "Algorithms, prefix performance and per-class metrics",
  字段格式不符合事件协议: "The fields do not match the event format.",
  参数无效或与现有记录冲突:
    "Invalid parameters or a conflict with an existing record.",
  配对码无效或已过期: "The pairing code is invalid or expired.",
  采集已暂停: "Collection is paused.",
  仅可审核完整回复: "Only completed replies can be reviewed.",
  "同层独立验证题少于 20 条":
    "This group has fewer than 20 independent validation items.",
  同层已审核样本不足: "This group needs more approved samples.",
  设置无效: "Invalid settings.",
  请输入测试设置标识: "Enter a label for the test configuration.",
  请先启用主动诊断: "Enable active diagnostics first.",
  操作失败: "Request failed",
  语言: "Language",
  校准组不足: "Too few calibration groups",
  多个候选无法区分: "Ambiguous candidates",
  偏离登记画像: "Outside registered profiles",
  单一候选符合条件: "One supported candidate",
  语言或任务缺少覆盖: "Unsupported language or task",
  编码器不匹配: "Encoder mismatch",
  特征版本不兼容: "Incompatible feature version",
  模型版本无效: "Invalid model version",
  "{chars} 字符 · 约 {tokens} token · {tools} 次工具调用":
    "{chars} characters · about {tokens} tokens · {tools} tool calls",
  "本页 {shown} 条 · 库内 {total} 条":
    "{shown} on this page · {total} in the database",
  "第 {page} 页": "Page {page}",
  "最近 500 次诊断中，同分区同难度有 {count} 项有效评分。八项齐全后显示雷达图。":
    "Among the last 500 tests, {count} scores match this split and difficulty. The radar chart appears once all eight skills have scores.",
  "{value}% 档": "{value}% band",
} as const;
export type Key = keyof typeof english;
type Locale = "zh-CN" | "en";
const names: Record<string, Key | "ChatGPT" | "Codex"> = {
  graded: "已评分",
  invalid_output: "输出格式无效",
  sandbox_required: "需要隔离评分",
  sandbox_unavailable: "隔离评分不可用",
  timeout: "评分超时",
  too_few_calibration_groups: "校准组不足",
  ambiguous_candidates: "多个候选无法区分",
  outside_registered_profiles: "偏离登记画像",
  unique_supported_candidate: "单一候选符合条件",
  unsupported_language_or_task: "语言或任务缺少覆盖",
  encoder_mismatch: "编码器不匹配",
  incompatible_features: "特征版本不兼容",
  invalid_version: "模型版本无效",
  untrained: "尚未训练",
  short_response: "回复过短",
  full_response_transfer: "沿用完整回复校准，前缀表现待验证",
  matching_prefix: "已按当前前缀长度校准",
  full_response: "完整回复校准",
  chatgpt: "ChatGPT",
  codex: "Codex",
  local: "本地模型",
  live: "实时采集",
  import: "历史导入",
  replay: "受控回放",
  controlled: "受控实验",
  known: "符合画像",
  unknown: "未知来源",
  insufficient: "证据不足",
  anomaly: "待核查",
  partial: "生成中",
  final: "已完成",
  cancelled: "已取消",
  error: "出错",
  reported_switch: "报告标识切换",
  report_revision: "同条回复标识更新",
  new_identifier: "首次观测标识",
  dom_report_difference: "页面与报告不同",
  report_fields_differ: "报告字段不同",
  different_identifiers: "选择与报告标识不同",
  same_identifier: "标识一致",
  unavailable: "无法比较",
  drift: "统计变化",
  approved: "已审核",
  pending: "待审核",
  quarantined: "已隔离",
};

const skillKeys: Record<string, Key> = {
  math: "数学",
  logic: "逻辑",
  coding: "编程",
  instruction: "指令遵循",
  context: "长上下文",
  planning: "规划",
  robustness: "鲁棒性",
  tools: "工具",
};

const LanguageContext = createContext<{
  locale: Locale;
  change: (locale: Locale) => void;
} | null>(null);
export function LanguageProvider({ children }: { children: ReactNode }) {
  const [locale, change] = useState<Locale>(() =>
    localStorage.getItem("amo.language") === "en" ? "en" : "zh-CN",
  );
  useEffect(() => {
    document.documentElement.lang = locale;
    localStorage.setItem("amo.language", locale);
  }, [locale]);
  return (
    <LanguageContext.Provider value={{ locale, change }}>
      {children}
    </LanguageContext.Provider>
  );
}

export function useI18n() {
  const state = useContext(LanguageContext);
  if (!state) throw new Error("Missing LanguageProvider");
  const { locale } = state;
  function t(key: Key, values?: Record<string, string | number>) {
    const text = locale === "en" ? english[key] : key;
    return values
      ? text.replace(/\{(\w+)\}/g, (match, name) =>
          String(values[name] ?? match),
        )
      : text;
  }
  function label(code?: string) {
    if (!code) return "—";
    const key = Object.hasOwn(names, code) ? names[code] : undefined;
    if (!key) return code;
    return key === "ChatGPT" || key === "Codex" ? key : t(key);
  }
  function message(value: string) {
    if (Object.hasOwn(english, value)) return t(value as Key);
    if (value.startsWith("操作失败 · ")) return t("操作失败") + value.slice(4);
    return value;
  }
  const dimensions: Record<string, string> = Object.fromEntries(
    Object.entries(skillKeys).map(([k, v]) => [k, t(v)]),
  );
  const date = (time: string) =>
    new Date(time).toLocaleString(locale, { hour12: false });
  return { ...state, t, label, message, date, dimensions };
}

export function LanguagePicker() {
  const { locale, change, t } = useI18n();
  return (
    <select
      aria-label={t("语言")}
      value={locale}
      onChange={(e) => change(e.target.value === "en" ? "en" : "zh-CN")}
    >
      <option value="zh-CN" lang="zh-CN">
        简体中文
      </option>
      <option value="en" lang="en">
        English
      </option>
    </select>
  );
}

export function errorMessage(error: unknown) {
  return error instanceof Error ? error.message : String(error);
}
