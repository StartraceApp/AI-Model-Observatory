# 训练、拒识与离线复验

## 本机实验结果

805 个共享提示合并为 794 组，按组隔离训练、验证、校准、测试。最终测试有四个已登记来源各 119 条，另有 119 条来自整类留出的 Mixtral。下表按验证集选型，闭集准确率只统计 476 条已登记来源。明确归因的分母涵盖全部 595 条。两个 MLP 对照均达到本轮迭代上限，报告保留收敛警告。

| 输入与验证选型 | 闭集准确率及按组重采样 95% 区间 | Macro F1 | ECE | 明确归因 | 明确归因中正确 | 未知检出 |
|---|---|---:|---:|---:|---:|---:|
| 文本统计 · LightGBM | 67.65% [62.82%, 72.48%] | 0.675 | 0.039 | 92/595 | 86/92 | 1/119 |
| 文本统计及 MiniLM · XGBoost | 65.55% [60.71%, 70.38%] | 0.654 | 0.051 | 123/595 | 115/123 | 1/119 |

两组方案分别把 4 条、6 条未知回复误归为已知，其余大量样本得到“证据不足”。单独使用 MiniLM 向量的逻辑回归闭集准确率为 40.55%。当前数据支持保留弃判，无法可靠发现新模型。所有结果仅用于离线方法研究。[七种统计分类方案](../experiments/ml/style-report.json) · [九种含语义及消融方案](../experiments/ml/semantic-report.json)

| 估算前缀长度 | 已登记样本 | 统计方案闭集准确率 | 含语义方案闭集准确率 |
|---:|---:|---:|---:|
| 64 | 438 | 47.03% | 48.40% |
| 128 | 393 | 49.62% | 48.85% |
| 256 | 332 | 60.84% | 60.24% |
| 512 | 208 | 76.44% | 72.12% |
| 1024 | 22 | 72.73% | 68.18% |

代码迁移只剩四个测试提示。16 条已登记来源的最高排名命中 8 条，20 条测试回复全部触发未覆盖任务保护。缺少可信的跨客户端、跨时间和独立中文测试数据。[迁移结果](../experiments/ml/task-transfer-report.json)

另做探索性拒识对照。仅使用原训练区的 437 个提示组，重新分区并轮换五个留出来源。每轮只用已知校准组拟合 5% 上尾阈值，单独检验拒识分数。下表为各轮宏平均。四种分数对未知类的区分能力均较弱。结果未参与前述验收模型的选型。[逐轮结果与按单条校准的对照](../experiments/ml/open-set-report.json)

| 组内取最大值 | 未知检出率 | 已知误拒率 | AUROC |
|---|---:|---:|---:|
| 最近类别中心 | 3.33% | 3.79% | 0.526 |
| 收缩 Mahalanobis 距离 | 3.94% | 4.55% | 0.539 |
| Isolation Forest | 3.03% | 2.20% | 0.520 |
| 逻辑回归低置信度 | 0.30% | 0.23% | 0.528 |

本机 CPU 预热后，32 对历史问答的特征提取 P95 分别为 2.62 ms 和 74.78 ms。单次分类 P95 分别为 0.85 ms 和 1.12 ms。提取耗时不含采集传输或 UI 渲染。两个训练比较进程峰值工作集约为 386 MiB 和 715 MiB。[提取实测](../experiments/ml/latency.json)

AMO 为每个客户端单独训练。初次运行显示“证据不足”。候选标签描述已经登记过的行为画像，可信程度受原始标签来源限制。网页报告标签只支持检验“像不像历史上这样报告的回复”。推理强度、模型版本或客户端更新后，先按相同条件核查样本覆盖，再选择是否建立新基线。

## 从已审核记录训练

在项目目录激活 Python 环境。以下命令使用默认 AMO 数据目录，也可用 `--model-dir` 指定其他模型目录。将 `VERSION` 替换为训练打印路径中的版本号。

```powershell
amo training-data approved.jsonl --client chatgpt
python -m amo.ml train approved.jsonl --client chatgpt --freeze-only
python -m amo.ml evaluate --client chatgpt --version VERSION
python -m amo.ml activate VERSION --client chatgpt
python -m amo.ml evaluate next-period.jsonl --client chatgpt
```

省略 `--freeze-only` 会在完成训练和评估后原子切换活动版本。运行 `activate` 指向旧版本即可回滚。每版保存模型、清单、SHA-256 和评估报告。joblib 仅适合从本机可信训练目录加载。清理敏感记录时也需按需删除对应的导出文件和训练产物，再用保留样本重训。

JSONL 每行代表一条回复。必需字段为 `client`、`features`、`label`、`label_source`、`conversation_id` 和 `family_id`。建议使用稳定的匿名 ID，并提供 `sample_id`、含时区的 `timestamp`、`environment`、`metadata`。同一模板的改写应共用题族 ID。训练仅接收 `controlled` 和 `reported` 来源，排除 `quarantined`、选择器和分类器推断标签。版本及推理配置需要分别识别时，在导入时为每一组合分配独立标签，并保留来源。

- 有完整时间戳时按时间前推，丢弃跨边界的组。缺少时间戳时按固定种子分组。对话、题族、样本任一相同就合并，传递关系也合并。显式 `split` 可指定 train、validation、calibration、test，须自行确保时间和环境隔离，程序会拒绝跨区的关联组。
- 训练集拟合变换和候选模型，验证集按 Macro F1 选型，校准集拟合温度与拒识阈值。测试集报告全部候选结果。后续根据测试结果调整模型时，应另取新验收集。带输入文件的 `evaluate` 会拒绝与既有任一分区重合的 ID。
- `--unknown LABEL` 可重复，用于整类留出。另用 `--holdout language zh`、`--holdout task code`、`--holdout environment ENV` 或 `--holdout client codex` 做迁移测试。迁移命令使用未指定 split 的输入，剔除与留出样本相连的其他训练候选，产物限制在评估用途。
- `prefix_features` 可嵌套各里程碑的特征，例如键 `"64"`。按完整回复完成分区后，只有校准集和测试集展开前缀，并移除完整回复的元数据。也可在这两个分区提供独立 `prefix_tokens` 行，使用相同 sample_id。前缀只允许使用当时已观察到的计时、工具和报告信息。后续前缀替换前一次暂定结果，同一回复只算一次独立证据。

## 信号和拒识

A 使用经清理的文本统计、形态二元和三元组、常用虚词、连接词、结构、代码 AST 摘要、问题覆盖率及可选本地向量。B 加入可见延迟、间隔、字符速度和归类后的工具顺序、耗时、失败及连续重试。C 再加入用户选择、报告标识和推理设置。A/B 使用独立字段白名单。顶层行为判断优先采用有时序或工具证据的 B，其余采用 A。若 C 与监督标签共享报告字段，其成绩反映元数据一致性。缺少增量信号的方案标记 `same_as`。

提取器在内存中过滤常见身份声明、标识和敏感文本。新别名可通过逗号分隔的 `AMO_MODEL_ALIASES` 加入。对新供应商、用户直接要求自报身份、模板化签名及引用内容应抽查残余泄漏。默认保留结构统计，形态 n-gram 表示词形类别。中文按汉字统计。语言标签根据汉字与拉丁字母占比估计，`en` 可包含其他拉丁文字。长度代理按汉字、符号及每四个连续词内字符估算。字符速度使用清理后的字符数除以首段内容至结束的时长。间隔描述可见事件到达节奏，受客户端缓冲、排队、网络和工具等待影响。

`probabilities` 是给定已登记类别的条件分布。独立校准数据拟合温度。前缀在长度、类别覆盖和组数满足条件时单独校准，其他长度标明 `full_response_transfer`。未覆盖的语言与任务组合、过短回复、编码器不兼容或校准组不足返回证据不足。默认最短 32 个估算单位，可用 `--min-tokens` 调整并复验。

每个校准组取最不利分数，按保守上尾秩检验与最近类别中心的标准化距离，兼容性 p 值过低标记未知。另以最佳原始分数与各候选的分差构造集合。仅唯一候选通过才显示明确标签。默认每项 `--alpha 0.05` 至少需要 19 个独立校准组。该参数是单项尾部目标，时序依赖、分布迁移和多重检查会改变长期误报率。未知分数为兼容性统计量。应同时查看未知召回、已知误拒、覆盖率、被接受样本准确率和校准误差。闭集指标包括判为证据不足的已知样本，用于衡量排序。样本量和分布变化可能使不同长度下的准确率无法直接比较。

## 本地编码与算力

默认仅使用 CPU。安装 `semantic` 可选依赖，将 `AMO_ENCODER_DIR` 指向已有的 `model.onnx` 与 `tokenizer.json`。支持 BERT 类输入及首输出为逐词元向量或句向量的模型。最多读取 512 个编码器词元，默认均值池化。设置 `AMO_ENCODER_POOLING=dc-ac` 可对逐词元输出附加首个余弦变化分量，作为 READER 思路的轻量对照。模型和分词器摘要、池化方式与向量维数随画像冻结。语义向量可能包含话题或敏感信息，只有明确开启向量保存才适合从本地历史记录训练含向量的模型。

默认单线程编码。可用 `AMO_ENCODER_THREADS` 调整，兼容 GPU 运行时支持 `AMO_ENCODER_DEVICE=cuda`。安装 `experiments` 增加 LightGBM 与 XGBoost，后者可选 `AMO_XGB_DEVICE=cuda`。GPU 运行需兼容驱动、运行时和构建。若编码失败，保留可用文本指标并显示缺失状态。CPU 训练包含逻辑回归、线性 SVM、随机森林、MLP、软投票和可用增强模型。可重复指定 `--algorithm` 限制比较范围。

## 复现实验

仅在本地开展非商业方法研究。数据来自 Stanford Tatsu Lab 的五组历史输出，仓库代码采用 Apache-2.0，发布的数据集标注 CC BY-NC 4.0。保留来源和相应模型的使用条件。脚本只在显式下载步骤获取公开文件。固定提交、输入摘要与留出来源见 [来源清单](../experiments/ml/sources.json)、[原仓库](https://github.com/tatsu-lab/alpaca_eval/tree/cd543a149df89434d8a54582c0151c0b945c3d20)、[数据卡](https://huggingface.co/datasets/tatsu-lab/alpaca_eval)。

```powershell
python -m experiments.ml.alpaca --download
python -m experiments.ml.alpaca --text-only
python -m experiments.ml.open_set
python -m amo.ml train experiments/ml/private/style.jsonl --client alpaca_eval --model-dir experiments/ml/private/models --unknown Mixtral-8x7B-Instruct-v0.1 --freeze-only
```

语义实验使用 Apache-2.0 的英文 MiniLM 量化 ONNX。将 `onnx/model_quantized.onnx` 改名为 `model.onnx`，与同一模型的分词器一起放入本地目录。下例在 PowerShell 中运行。权重 SHA-256 为 `afdb6f1a0e45b715d0bb9b11772f032c399babd23bfc31fed1c170afc848bdb1`，分词器为 `da0e79933b9ed51798a3ae27893d3c5fa4a201126cef75586296df9b4d2c62a0`。[模型卡与文件](https://huggingface.co/Xenova/all-MiniLM-L6-v2)

```powershell
$env:AMO_ENCODER_DIR = (Resolve-Path experiments/ml/private/minilm).Path
$env:AMO_ENCODER_POOLING = "dc-ac"
python -m experiments.ml.alpaca
python -m amo.ml train experiments/ml/private/samples.jsonl --client alpaca_eval --model-dir experiments/ml/private/models --unknown Mixtral-8x7B-Instruct-v0.1 --freeze-only
python -m experiments.ml.alpaca --task-transfer
python -m experiments.ml.latency
```

以共享提示对齐来源。数字归一后，字符 3–5 元 TF-IDF 余弦相似度至少 0.8 的提示、清理后相同且至少 100 字符的答案，连同各自关联样本并入同组。近义改写仍可能漏合并。四个已登记来源为 Llama 3 8B、Mistral 7B v0.2、Qwen2 72B 和 Gemma 7B。Mixtral 8×7B 只在最终测试计入未知。工具与时序缺失，B/C 合并为同一证据结果。代码任务迁移另将代码提示族从训练、验证、校准中移除，只评估原测试分区的代码任务，使用预先指定的逻辑回归。公开来源缺少当前客户端、真实后端、统一服务时间和受控推理预算。中文语义识别需要另选多语编码器和中文独立验收样本。
