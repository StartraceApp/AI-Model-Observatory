# AMO 研究核查与方法选择

核查日期为 2026 年 12 月 4 日。下文给出原作者的实验结果，并明确标出 AMO 的独立回放。模型端点可能因路由、配置、客户端和系统提示变化而改变输出。对公开报告标签训练的分类器，其概率描述样本与登记标签的关系。即使分类正确，底层权重仍可能不同。

## 客户端元数据

三个参考项目都能定位到公开源码和 MIT 许可证。核查了以下固定提交的实现、文件树和授权文本，三个仓库均未附带能独立证明底层权重身份的标注对照集。如复用其代码，需随副本保留版权与许可声明。

| 项目与固定提交 | 源码中的实际做法 | AMO 的处理 |
|---|---|---|
| ChatGPT Receipts · [采集](https://github.com/Lex-au/chatgpt-receipts/blob/d54315480e62adc6c3945a9ce6c30666f5530672/inject.js) · [合并](https://github.com/Lex-au/chatgpt-receipts/blob/d54315480e62adc6c3945a9ce6c30666f5530672/shared.js) · [许可](https://github.com/Lex-au/chatgpt-receipts/blob/d54315480e62adc6c3945a9ce6c30666f5530672/LICENSE) | 读取 fetch 响应副本，识别 SSE 整条消息、增量补丁和历史 JSON。显示报告时优先 resolved_model_slug。选择信息缺失时最终回退到 model_slug。 | 分列保留字段。未看到选择器就保留缺失。历史数据缺少发送现场时，无法重建首内容延迟。 |
| GPT-Monitor · [采集与提示规则](https://github.com/Kaede-118/GPT-Monitor/blob/16100807b4f5c64da63d7b808bf6f4550827c7ba/background/monitor.js) · [许可](https://github.com/Kaede-118/GPT-Monitor/blob/16100807b4f5c64da63d7b808bf6f4550827c7ba/LICENSE) | 消息级优先 model_slug，辅以流元数据。界面根据名称中是否含 mini 提示性能变化。 | 两项目的字段优先级有差异。AMO 显式显示冲突，以客观成绩评估能力。 |
| Codex Model Watch · [日志与探针](https://github.com/ysh1112/codex-model-watch/blob/2f78faee4e164691f62b4b0524e124262c7abf05/codex_model_watch.py) · [许可](https://github.com/ysh1112/codex-model-watch/blob/2f78faee4e164691f62b4b0524e124262c7abf05/LICENSE) | 按偏移续读 JSONL，关联 turn_context、token_usage_record、task_complete 与 token_count。另有读取账户凭据的主动请求。其识别流程对每个来源发出 3×14+4+3 次请求，默认目标和四个参照合计 245 次。分类重合、数值距离、代码风格按固定权重合成相似度。 | 仅参考日志关联方法。轮次配置、实际报告、额度和主动成绩各自保留来源。固定相似度缺少独立概率校准。 |

公开实现只能说明作者尝试解析过哪些格式。每次适配都要在获准环境记录采集日期、页面构建、浏览器版本、字段路径、匹配消息数与缺失原因。历史导入、合成回放和真实在线接收需独立验收。OpenAI 个人服务条款限制自动提取数据和输出，部署前需核对适用协议与授权范围。[个人条款](https://openai.com/policies/terms-of-use/) · [欧洲条款](https://openai.com/policies/eu-terms-of-use/) · [官方导出](https://help.openai.com/en/articles/7260999-exporting-your-chatgpt-history-and-data)

浏览器主环境与页面共享执行上下文，页面传来的信息应视为客户端观察。配对凭据由扩展后台处理。响应副本的慢速读取分支可能累积缓冲，需给解析副本设置字节、时间和并发限制，并测试页面原流仍能完成。[Chrome 执行环境](https://developer.chrome.com/docs/extensions/reference/manifest/content-scripts) · [Fetch 响应副本](https://developer.mozilla.org/en-US/docs/Web/API/Response/clone)

## 自然输出归因与开放集

**READER，使用 2606.10794 v3。** 该版本研究多轮、题目变化的来源识别。Agent500 包含 500 个提示与 100 个登记来源的 50,000 组交互，来源中本地与 API 各占一半。本地代理编码器读取可见问答，在回复位置抽取长度归一的直流与第一交流频率分量，再用线性分类器和贝叶斯证据累积判别来源。代理表示来自研究者自己的模型。作者报告 READER-Qwen 在百类闭集下单条准确率 50.4%，累积 100 条同源回复时为 96.2%。输出长度和 Math100 迁移改变效果。同一回复的多个前缀、同对话的相关样本以及可能经历路由切换的窗口均不满足简单累乘独立证据的条件。作者仓库的索引声明代码 MIT，数据仅供研究复现且仍受上游约束。核查时仓库 API 返回 404，未能固定源码、验证 LICENSE 或独立复现。AMO 的本地嵌入基线应按自身验证集报告结果。[论文 v3](https://arxiv.org/html/2606.10794v3) · [作者仓库](https://github.com/LeoJeshua/READER)

**M4GT-Bench，ACL 2024。** 多语言、多领域的人机文本基准包含具体生成来源归因任务。检查固定提交中基于代理词序排名的 GLTR 特征和分类代码。其 Task B 提供逻辑回归与 SVM 基线。读到的特征提取脚本有一处分箱分支缺少赋值，复用前需要边界测试。仓库未核实统一许可，子目录许可要单独检查。对 AMO 最有用的实验是留出整类语言、任务或生成来源，观察性能和拒识是否同时稳定。[论文](https://aclanthology.org/2024.acl-long.218/) · [特征实现](https://github.com/mbzuai-nlp/M4GT-Bench/blob/e33e38b2871f38331056ea7acd35cc1e4c0f97f5/src/extract_gltr_features.py) · [分类实现](https://github.com/mbzuai-nlp/M4GT-Bench/blob/e33e38b2871f38331056ea7acd35cc1e4c0f97f5/src/gltr_svm.py)

**OpenMax。** 核查作者图像分类实现。该方法对已知类别的激活距离拟合 Weibull 尾部，将部分概率质量转给未知类别。原代码围绕千类视觉任务，文件头采用 BSD 三条款，libMR 许可需另查。迁移到语言模型归因时，应在独立未知来源上估计拒识率和已知来源误拒率。短文本或训练覆盖不足需要单列。只有具备代表性的已知及未知样本才能检验开放集概率。[算法实现](https://github.com/abhijitbendale/OSDN/blob/c13b7697c52f6748dc29f4387deced4daa6d6239/compute_openmax.py)

## 主动探针与序贯变化

**One Token Is Enough，2607.10252 v1。** “单 token”指一次请求的输出预算。研究对 OpenRouter 上 165 个来源，按 10 个任务和 4 种语言重复采样，以奇偶次拆分参照和验证样本，比较经验分布的 Jensen–Shannon 散度。完整 40 个条件下，作者报告身份核验等错误率 7.3%。只选 8 个条件仍需约百次请求。该错误率对应误接收和误拒绝相等的操作点。实际长期运行还需验证跨日期、供应商和温度的误报。核查 Zenodo 归档条目、文件清单和许可，代码 MIT，数据 CC BY 4.0。当前环境未取回压缩包复跑。可在获准的主动模式比较每个条件的样本信息量和成本。[论文 v1](https://arxiv.org/html/2607.10252v1) · [代码归档](https://zenodo.org/records/21278793) · [数据归档](https://zenodo.org/records/21278557)

**Stability Monitor，Project VAIL，2603.19022 v1。** 核查论文的受控改动与线上监测设计。每批指纹需 800 次短响应请求，对每题的嵌入样本求能量距离，再跨题求和，题内置换评估偏移并累积证据。受控的多数改动在下一批触发，温度从 0.7 改为 0.6 则用了 18 批。检测延迟必须连同采样频率与请求总数报告。论文许可为 CC BY 4.0，尚未核实可独立复用的引擎源码及数据再分发许可。自然对话的任务组成会变，需要另外验证分层校正和时间依赖。[论文](https://arxiv.org/html/2603.19022v1) · [出版记录](https://doi.org/10.1145/3786335.3813194) · [项目](https://arena.projectvail.com/)

**B3IT，ICML 2026。** 方法寻找多个首输出都有出现机会的输入，以短输出分布检测端点变化。已检查固定提交的脚本、配置和 phase_2.json。AMO 用其中一个 Mistral 服务的公开序列独立回放，从 26 个提示选择 20 个，覆盖 37 批。估计变化起点为 2026 年 1 月 30 日 UTC，2 月 1 日确认。该回放说明检测器可在这段记录上定位分布变化，后端变化原因仍未知。未核实仓库统一许可。本项目结果文件记录源 URL、SHA-256、缺失统计和日期。[论文](https://proceedings.mlr.press/v306/chauvin26a.html) · [作者代码与数据](https://github.com/timothee-chauvin/token-efficient-change-detection-llm-apis/tree/ad2f69295797a5f03e7b480246080d91087d9007/b3it_demo) · [本地回放结果](../experiments/drift/b3it.json)

**序贯误报控制。** E-detectors 在相应原假设和条件期望成立时可控制无变化平均告警等待长度。该量和固定观察期限内至少一次误报的概率有不同定义。对相关会话、多个模型画像和多检测器并行监控，应在保留时序的无变化回放中联合校准，并报告每个观察期限的误报率和确认延迟。作者 R 模拟仓库采用 MIT 许可。[论文](https://nejsds.nestat.org/journal/NEJSDS/article/59/text) · [固定版模拟仓库](https://github.com/shinjaehyeok/e_detector_paper/tree/2fbf585457e31495978cdf7c075f43d0b15961d2)

**SWAP，2611.35912。** 这项预印本按随机顺序，对同题的高低推理设置重复配对比较，以可交换性和序贯证据检验预期优势。作者在 11 家供应商的 27 个模型上报告有 20 个通过认证。无法拒绝可交换性时，仍可能是题目过易、设置效果相近或样本太少。源码和数据许可尚未核实。用于主动诊断时应保留题目难度、随机顺序、成本及同一服务窗口，结论仅覆盖测试期间。[预印本](https://arxiv.org/abs/2611.35912)

## 评估口径

- 单条自然回复归因、重复短探针身份核验、标准题能力分数和连续分布变化各有不同的分母、代价及标签可信度。报告应写明数据来源、客户端、时间、分割方法、覆盖率、拒识率、误报率与检测延迟。
- 已知类概率须标明候选范围和校准版本。开放集验证需把整类来源从拟合和校准中留出，并单独构造陌生任务与网络扰动对照。模型名称、选择器、固定自述、消息 ID 和含标签的上下文都可能造成泄漏。
- 优先用受控本地模型或许可清晰的固定输出测量方法。只有具备对应客户端、版本和推理设置样本后，才能报告该画像的实测识别效果。合成夹具用于验证传输、合并和故障处理。

