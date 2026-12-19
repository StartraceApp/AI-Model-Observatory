# 星鉴的 Dubias 离线检测器

数字指纹用于比较**专门生成的三份数字序列**。分词器探测则比较**同一接口对不同文本报告的输入 token 数**。两项都需要独立探测，无法用普通聊天正文替代。分词器可由多个型号共用，同一接口也可能随时间改变路由。检测结果仅说明这轮探测与哪些参考相似，不能补出过去某一条聊天缺失的服务端回执。

## 随包数据

本版固定 [Ikaleio/dubias 的 63661b98 提交](https://github.com/Ikaleio/dubias/tree/63661b98e1581599a4b3483aa328bba97e4483e9)，遵循 [MIT 许可证](../third_party/dubias/LICENSE)。采用 Python SDK lmfpd 0.2.2 和 [lmfpd-data 0.0.1797250107772](https://www.npmjs.com/package/lmfpd-data/v/0.0.1797250107772) 的对应检测器。2026 年 12 月 14 日的库包含 83 个模型、3,565 份回答对应的参考特征、62 种分词器和 72 个候选探针。

- `amo/dubias_vendor` 保留上游评分器、解码器、特征处理、类型、挑战生成和题面模板。仅将题面资源定位到实际包名，省去上游在线下载和远端调用逻辑。
- `third_party/dubias/shared_detector.bin` 是上游完整的冻结检测器，包含样本特征和校准参数。配套 `bank.json` 从上游元数据提取型号、家族和样本数。星鉴无须分发原始样本文本。
- `tokenizer_bank.json` 是原版探针、计数与模型别名库。`amo/dubias_tokenizer.py` 用 NumPy 实现上游 [后验估计](https://github.com/Ikaleio/dubias/blob/63661b98e1581599a4b3483aa328bba97e4483e9/shared/tokenizer-posterior.ts) 和 [选题流程](https://github.com/Ikaleio/dubias/blob/63661b98e1581599a4b3483aa328bba97e4483e9/shared/tokenizer-probe.ts)。

开发目录使用 `third_party/dubias/`。Windows 发行包将该目录内的五个文件一起放在 `models/dubias/`。两个位置共用同一份 [SHA-256 清单](../third_party/dubias/manifest.json)。仅当开发目录不存在时才查找发行包目录，若文件损坏则停止加载。程序首次加载时核对固定的清单摘要、每份文件、模型顺序、参考数量、生成时间和校准参数。文本摘要统一按 LF 验证，二进制按原始字节验证。

## 接口及结果

`amo.dubias` 本身不访问网络、不读取凭据、不写入聊天记录。生成题目和本地评分不消耗模型额度。调用方将挑战题发给真实模型，或请求远端 token 计数，可能使用配额。应使用同一端点、同一型号、隔离的新请求和一致的封装，避免带入对话或工具上下文。

1. `info()` 返回经校验的模型列表、版本、样本数、探针数及二进制摘要。
2. `challenges()` 生成三道多语言随机题，每题含 `id`、`prompt` 和目标个数 `count`，目标在 292 至 332 之间且各不相同。调用方按原顺序取三份回答。
3. `analyze(questions, answers)` 按上游严格规则计分。每份至少需要 80 个且达到要求数量的 55%，超过目标的部分不计分。返回 `valid` 和 `counts`。有效回答不足时为 `insufficient`，序列形态异常时为 `atypical`，这两种都不排名。成功时 `status=ok`，`ranking` 按原始分数 `score` 降序排列。`share` 是在现有 83 个候选内部校准的相对概率，所有候选相加为 1。若真实模型不在库里，仍可能出现高分。
4. `probe_tokenizer(count_tokens, model, max_calls=12)` 调用同步回调 `count_tokens(prompt: str) -> int`。回调只接收探针文本，返回该请求实际报告的完整输入 token 数，不能用输出 token 或估算值代替。预算包含开头与结尾两次基线测量，默认至多 12 次，上限 22 次。预算低于 6 时不调用。回调异常直接抛给调用方，检测器不会自动重试。

分词器结果中，`kind=exact` 表示最像已知类别，`related` 表示像某类的未收录变体，`unknown` 表示未识别。类别在 `family`，该判断对应的概率在 `share`。`claim_share` 针对声明型号的预期分词器计算。仅当类别为 `exact` 且概率至少 90% 时才给出一致性判断。此时声明型号的概率至少为 90% 则 `match` 为真，至多 10% 则为假。其他情况或型号映射未知时为空。

## 输入计数不稳定时

Codex 封装中的固定前后缀会随基线一起扣除。离线给 62 类探针分别加上 11,100 个固定输入 token 后，仍能识别全部 62 类。如果同一基线前后相差 1 个 token，星鉴就会暂停这次判断。两次基线相同也不能完全排除隐藏上下文波动。离线给中间十个探针的计数交替加减 1，62 种分词器都仍能找对家族，却都会被原算法归为近亲。为避免误报，星鉴保留近亲结果供参考，停用这类结果的一致性判断。

证据不足时 `status=insufficient`，`match` 为空，`reason` 仅含原因代码。该接口不输出逐次 token 数、探针原文或对话。

| 原因代码 | 含义 |
| --- | --- |
| `baseline_drift` | 前后两次空探针的输入计数不同，`baseline_delta` 为末次减首次。 |
| `invalid_count` | 计数缺失、非正整数或超出范围。 |
| `no_input_signal` | 首批探针相对空探针都没有增加输入计数，提前结束。 |
| `budget_too_small` | 预算少于 6 次，未发起探测。 |
| `too_few_probes` | 有效探针少于 4 个。 |

## 复核和更新

本版另以对应 Git 对象校验过的完整公开留出集回放 166 组，每组 3 份数字序列。首选与上游报告逐组一致，152 组命中标注。该结果仅适用于这份专门的公开测试集，无法推断日常聊天识别率。

离线运行 `python -m pytest -q tests/test_dubias.py`。用[上游留出集](https://github.com/Ikaleio/dubias/blob/63661b98e1581599a4b3483aa328bba97e4483e9/holdout/report/latest.json)中的一组三份公开数字序列核对校准排名，并用样本库中的计数核对探针顺序、概率、预算和异常处理。此测试只能验证实现的一致性。

维护者在干净的开发检出中运行 `python scripts/vendor_dubias.py` 可复核或恢复缺失的参考文件，需 GitHub CLI、curl 和 PyArrow。脚本只下载固定版本的公开文件，按 Git 对象摘要和 npm 包 SHA-512 校验来源，并交叉核查两个渠道的二进制。发现已有文件内容不同会停止。升级时需同时复核提交、版本、许可证、校准数据、分词器逻辑和测试向量，再更新 `amo/dubias.py` 固定的清单 SHA-256。运行中的星鉴不会执行供应脚本。
