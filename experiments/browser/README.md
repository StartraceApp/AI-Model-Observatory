# 双浏览器本机回放

2026 年 12 月 5 日（北京时间），Windows 上的 Edge 与 Chrome for Testing 都通过了扩展回放。构建与类型检查、8 项单元测试和 Python 回放脚本的 Ruff 检查均通过。[脱敏运行记录](results.json)

| 浏览器 | 模拟服务与界面 | 真实 FastAPI 和 SQLite |
|---|---|---|
| Microsoft Edge 158.0.4370.45 | 通过，9 次上报 | 6 次上报，合并为 2 条完整回复 |
| Chrome for Testing 159.0.8154.6 | 通过，9 次上报 | 6 次上报，合并为 2 条完整回复 |

更新历史记录与 SSE 的合并逻辑后，已在两个浏览器中重跑真实本机后端测试。两次均通过。重新打开夹具页面后，数据库仍保留流报告、页面与报告的差异、首内容计时和中间检查点。上表和 JSON 中的真实后端结果取自这次复测，模拟服务结果沿用上一轮。

每轮都创建独立浏览器配置和只匹配回环页面的测试构建。测试页面、历史 JSON 与 SSE 输入来自固定夹具。模型调用数为零。真实后端路径由本机测试服务器转发 HTTP 请求，保留扩展 Origin，使用测试数据库生成的一次性码。运行结束后清理临时配置、配对和数据库。正式构建的站点为 chatgpt.com，服务地址为 127.0.0.1 的 18765 端口。当前 ChatGPT 页面字段、真实账户路由及商用模型分类准确率仍待单独验收。

## 重跑

在项目根目录打开 PowerShell，先按项目说明安装 Python 依赖。下面的 Chrome 路径对应本机保留的测试程序。其他机器可将它替换为官方 Chrome for Testing 的可执行路径。浏览器程序未纳入版本库。

```powershell
.\.venv\Scripts\ruff.exe check extension/tests/backend.py
Set-Location extension
pnpm install --frozen-lockfile
pnpm build
pnpm test

$env:AMO_BROWSER = 'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe'
pnpm test:browser
..\.venv\Scripts\python.exe tests/backend.py

$env:AMO_BROWSER = (Resolve-Path '.test-chrome/chrome-win64/chrome.exe').Path
pnpm test:browser
..\.venv\Scripts\python.exe tests/backend.py
Remove-Item Env:AMO_BROWSER
```

本机 Chrome 包来自 Google，已比对服务端 MD5、总字节数和 ZIP 各文件 CRC。归档 SHA-256 见结果文件。[官方包](https://storage.googleapis.com/chrome-for-testing-public/159.0.8154.6/win64/chrome-win64.zip)

## 验收范围

本轮还检查了页面、历史 JSON 和 SSE 三种来源标记。重访后实时消息保留 `web_capture=sse` 和 `sse_reported=true`。两种浏览器的真实本机数据库都仅含回放记录，默认字段审计均返回 `no_samples`。现场采集需另按[真实网页验收说明](../../docs/live-check.md)核对。

- 授权前没有事件。开启后历史 DOM、历史 JSON、流式和最终快照按消息合并。页面仍收到完整原流。停止后标记消失，后续页面变化不再上传。
- 默认回复模式省略提问。停止后单独勾选提问分析，再开启时仅使用前一轮可见问题并过滤邮箱和凭据。真实后端据此识别代码任务，记录包含问题长度，原文列仍为空。模拟服务另验证编号跳跃、多个用户消息、隐藏容器均跳过提问，停止后复选框重置。
- 夹具提供 75 ms 的浏览器 RTT 估值，模拟短暂切到后台，并在流传输中安排约 80 ms 的主线程长任务。四次回放都记录了有效的响应头耗时、长任务累计和曾隐藏状态，真实后端逐一核对数据库字段。此处数值只验证采集链路。浏览器接口缺失时允许留空，RTT 为 0 时省略。事件数量随页面快照合并时机可能变化。
- 模拟服务返回预设分类值。测试读取浏览器可访问性树，核对暂定标签、最终标签、条件概率、校准范围、DOM 与报告冲突说明。此处的数字只用来验证界面。模拟 401、409 会停止采集，429 仅产生本次会话的提示。超长正文会发空快照清除旧前缀特征。
- 真实本机服务初始没有模型，界面显示证据不足。数据库记录 64 个汉字的实际中间检查点，并从最终文本重建 64、128 两档特征。重访时保留原有冲突、工具事件、阶段和首内容耗时。两条回复都带 replay 来源，原文列均为空，检查点未存语义向量。
- 两种服务都检查请求体保持原样、隐藏文本和指定敏感样例经过滤、工具名称、推理设置、字段分列与事件序号。模拟服务的事件计数截止于故障注入前，真实服务计入一次重新打开页面后的上报。

[浏览器夹具与界面断言](../../extension/tests/browser.mjs) · [真实后端断言](../../extension/tests/backend.py) · [流解析单测](../../extension/tests/unit.test.mjs)
