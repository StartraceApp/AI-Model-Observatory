# 真实样本指纹库

## 查看本机数据

打开面板的「指纹分析」。全库覆盖汇总完整回复，按客户端、采集来源、标签依据、模型版本、推理设置和提取器分组。用户选择、页面标识、客户端配置都不能单独进入报告标签训练集。表中候选数仍需去重、检查长度、题族和独立分区。回放不计入。也可运行 `amo.cmd catalog`。

首次核查已选定的 Codex 对话有两条完整观测和一条进行中的观测。其配置和推理强度可见，服务端报告缺失。没有把配置作为训练真值。新回复可单独开启只读观察器。ChatGPT 在线样本仍待现场验证。

## 网页与官方导出

- 已有适用授权时，按[现场步骤](live-check.md)采集。面板的「核查最近24小时」只读在线样本，手动刷新。实际流、页面标记和时间需要逐项核对。
- 历史样本可直接用 Import-ChatGPT.cmd。按[官方导出说明](https://help.openai.com/en/articles/7260999-exporting-your-chatgpt-history-and-data)取得文件后只提供本机路径。向导支持 JSON 和 ZIP 内的 conversations.json 或数字分片，只读取匹配文件，不解压附件。一次解析一个对话，超大或损坏的对象可能中止。已提交的记录保留。
- 向导预览可解析数量、过期数量和可见报告数量。确认后仅导入保留期内的可见完整助手文本及相邻提问的派生特征。原文与向量开关必须关闭。默认保留 90 天，从回复时间算起。如确有需要，可先在面板自行调整。通用 import 命令沿用已有设置，不执行向导预览。
- 有分支的导出会话不参与相邻切换和持续路由判定。同一消息的实时采集与历史导入分别保留证据。新版写入的记录用本机匿名关联键去重并按会话分组。任一副本被隔离或标签不一致时不导出训练样本。旧版已导入记录缺少跨来源键，混用前需额外核对。未知题族和近似改写仍需人工分组。
- 没有可比较的标签和独立验证样本时保持未训练。不能用行为猜测补标签。冻结、回滚行为基线不回滚路由检验预算。对话详情最多展示连续 12 条同条件的已知类文本评分，仅供复核。

## 公开历史参考库

本机 Windows 数据目录下的 references 存放三个独立 SQLite 快照。合计 12,748 条可用输出，涵盖 17 个题库与来源组合。同一模型可能跨库重复，无法据此推断独立底层模型数量。标签由基准作者给出。快照仅用于本地非商业研究，许可和适用边界见[跨题库实验](open-set-next.md)。

| 快照 | 条数 | 用途 |
|---|---:|---|
| AlpacaEval 初始五来源 | 4,025 | 保留原分区，训练视图只含已登记来源的训练部分 |
| AlpacaEval 追加九来源 | 7,223 | 描述性特征，排除了 22 条空白或无可用特征输出 |
| Arena-Hard v0.1 三来源 | 1,500 | 描述性特征，保留题目聚类 |

来源版本和摘要存于 provenance，samples 保存数字行为特征、长度、语言、任务和分组信息。没有问答原文。追加库训练视图为空。所有公开库与产品在线数据库、活动模型目录分离。不同快照可能重复覆盖同一来源，不能把不同版本叠加当新样本。研究库不随源码包分发，也不随观测库清空、保留期限清理或备份。删除研究库时仅需移除相应公开快照。公开语料缓存另存于忽略目录。

[本次完整性报告](../experiments/reference-check.json)检查 SQLite 完整性、字段白名单、数值类型、分区交叉和训练视图。以下命令在项目 Python 环境运行。下载步骤只取固定版本公开资料，不调用模型。已有缓存可跳过下载。

~~~powershell
.venv\Scripts\python.exe -m experiments.ml.alpaca --download
.venv\Scripts\python.exe -m experiments.ml.alpaca --text-only
.venv\Scripts\python.exe -m experiments.ml.open_next --download
.venv\Scripts\python.exe -m experiments.build_reference
.venv\Scripts\python.exe -m experiments.extend_reference
.venv\Scripts\python.exe -m experiments.reference_check
~~~

公开研究结果不激活当前客户端分类器。请结合[拒识实验](open-set-next.md)和[路由回放](routing.md)检查误拒、漏报、弃权和样本稀疏问题。
