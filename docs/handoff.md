# 开发交接

## 入口与约定

仓库根目录包含 Python 服务、独立扩展和 React 面板。Windows 从 Start.cmd 或 amo.cmd 进入，Linux 从 bash amo.sh 进入。运行目录默认位于用户配置目录，可用 AMO_HOME 覆盖。实际运行端口为 18765。构建扩展时固定回环地址，如需改变端口必须同步构建配置。

- amo/schema.py 定义事件协议。新增采集器先建立字段来源、缺失语义和最小样本，再接入 ingest。跨客户端、来源和画像分别维护证据。
- amo/engine.py 负责回复幂等合并、标识切换、冲突、行为推断和基线观察。历史 DOM 缺乏可靠顺序，不能据此推断变化时间。流式检查点与最终文本重建前缀分开记录。
- amo/storage.py 按编号执行 SQLite SQL 迁移。新增迁移按顺序追加。当前采用原生 SQLite 事务和 WAL，导出 Parquet 使用 PyArrow。
- amo/codex.py 跟踪完整行、文件偏移和未结束轮次的重读起点。改变解析含义时递增解析器版本，并用真实授权样本重新核查。
- amo/ml 只从允许字段提取特征，按组分割、选型、校准和盲测。模型制品和实验报告独立版本化，活动清单原子替换。
- amo/drift 与 amo/capability.py 使用分层冻结基线。基线接口支持 target_fpr、horizon 和 planned_blocks。后者可预先分配多窗口误报预算，耗尽后停止新增统计告警。
- amo/diagnostics 的主动执行需要启用设置、端点限制、请求上限与交互确认。工具题为模拟任务，编程答案只在隔离容器内评分。
- extension 下独立维护页面桥接、内容脚本、后台配对和解析器。web 下维护可视化、筛选、评分和审核。两者分别执行 pnpm install --frozen-lockfile 和 pnpm build。

## 本地 API

面板使用 POST /api/pair 换取本机令牌，后续 HTTP 请求携带 Bearer。WebSocket /api/live 在首帧发送令牌，只传变更通知，页面再查询最新状态。扩展使用自己的来源绑定凭据。

- POST /api/events 接收单条累计快照。相同消息的序号必须递增，重复 event_id 返回已有结果。
- GET /api/state、GET /api/records/{id} 提供列表和详情。列表按页返回，图表基于当前页和筛选条件。导出覆盖全库匹配记录。
- POST /api/records/{id}/review 修改审核状态。POST /api/baselines/{profile} 冻结或恢复基线。GET /api/evaluations 返回已启用的评估报告，public=true 返回公开研究结果。
- POST /api/diagnostics/preview 和 score 分别生成题目与评分。GET /api/export/{json,csv,parquet} 导出派生记录。
- GET /api/health 供本机状态检查。POST /api/settings 更新开关。删除与清空通过面板显式确认。

## 续做顺序

1. 先运行 doctor、pytest、两个前端构建和双浏览器回放。以 Git 历史、验收报告和 experiments 下的 JSON 为检查点。
2. 有合适网页授权后，针对一次正常使用做完整现场验收。只归档脱敏字段、路径、解析器版本、关联结果和计时可见性。字段不可见时记录缺失。
3. 采集独立来源的可比数据，补充中文编码器验证、真实时间工具消融和跨客户端迁移。T1 受控标签应保留权重摘要与配置。T2 服务报告标签只能解释为报告来源。T3 选择与 T4 推断不能自动作为训练真值。
4. 优先改善未知拒识。采用全新的未知来源族与冻结验收批次，并同时报告错误接纳、错误拒绝、弃判、覆盖率和校准。当前公开验收结果已经查看，后续调参应使用独立新验收集。
5. 根据完成的独立验证选择发布版本。异常样本留在隔离区，使用审核、冻结、回滚流程。真实长期数据足够后再调整告警预算。

## 工作区边界

构建产物、临时依赖、原始公开语料、研究模型和真实运行数据库均从 Git 排除。实验下载脚本和输入摘要可用于重建。分发包只纳入跟踪文件、面板构建和扩展构建。用户真实会话正文、配对码和模型缓存不得写入仓库。
