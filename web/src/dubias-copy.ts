export const dubiasCopy = {
  手动比对: "Manual comparison",
  自动检测: "Automatic check",
  检测渠道: "Test channel",
  "本机 Codex": "Local Codex",
  其他网站: "Other sites",
  常用网站: "Saved sites",
  填写新网站: "Enter another site",
  网站类型: "Site type",
  兼容网页: "Compatible site",
  新对话地址: "New chat URL",
  "填写聊天网站的 HTTP 或 HTTPS 地址，去掉账号、查询参数和锚点。":
    "Enter a new chat URL with HTTP or HTTPS and no credentials, query or fragment.",
  模型名称: "Model name",
  返回列表: "Back to list",
  手动输入: "Enter manually",
  输入网页显示的完整型号: "Exact name shown on the site",
  选择模型: "Select a model",
  读取模型: "Load models",
  "正在读取…": "Loading…",
  "正在停止…": "Stopping…",
  "正在换题…": "Changing questions…",
  "未能确认复测状态，请先查看复测记录，避免重复发送。":
    "Submission unconfirmed. Check the retest history before trying again.",
  "首次使用时，按提示在独立浏览器窗口登录。":
    "On first use, sign in in the separate browser window if prompted.",
  存为常用: "Save to this device",
  移出常用: "Remove from saved",
  "无法更新常用网站，请检查本机存储权限。":
    "Could not update saved sites. Check local storage permissions.",
  停止检测: "Stop check",
  开始检测: "Start check",
  "仅限自建或获授权的网页。发送 3 道题，可能消耗该网站的额度。":
    "Use only sites you own or have permission to test. Three prompts may count against the site's quota.",
  "使用 Codex 订阅发送 3 道测试题，不发送聊天记录。":
    "Sends three test prompts on your Codex subscription. Your chat history stays private.",
  "状态未确认，请刷新查看，避免重复发题。":
    "Status unconfirmed. Refresh before sending more prompts.",
  "登录未完成。请在独立浏览器窗口中登录。":
    "Sign-in incomplete. Sign in using the separate browser window.",
  "找不到同名模型，请核对网页上的完整名称。":
    "Model not found. Check the full name on the site.",
  "网页已包含对话，请改用空白新对话的地址。":
    "This page contains a conversation. Use a blank new chat URL.",
  "无法识别网页控件，请检查网站类型和新对话地址。":
    "Chat controls not found. Check the site type and new chat URL.",
  "等待超时，已停止后续发题。": "Timed out. No further prompts will be sent.",
  "没有收到完整的数字回答。": "No complete number response received.",
  "请在目标网站关闭搜索和工具。":
    "Disable search and tools on the target site.",
  "网页检测组件不可用，请检查星鉴安装。":
    "Web checks unavailable. Check the Startrace installation.",
  "网页跳转到了其他网站，检测已停止。":
    "Stopped after a redirect to another site.",
  "检测窗口已关闭。": "The test window was closed.",
  "无法启动浏览器，请检查 Edge 安装。":
    "Could not open the browser. Check the Edge installation.",
  "请检查型号、登录和订阅额度。":
    "Check the model, sign-in and subscription quota.",
  本次检测: "Tested model",
  正在打开网页: "Opening the site",
  正在准备检测: "Preparing the check",
  请在检测窗口登录: "Sign in in the test window",
  正在读取模型: "Loading models",
  正在核对模型: "Checking the model",
  正在发题: "Sending a prompt",
  等待模型回答: "Waiting for a response",
  正在比对指纹: "Comparing fingerprints",
  等待开始: "Ready to start",
  已停止: "Stopped",
  检测中断: "Check interrupted",
  模型已读取: "Models loaded",
  "请检查检测目标及连接。": "Check the target and connection.",
  模型列表: "Model list",
  检测进度: "Check progress",
  "已发题 {n}/3": "Sent {n}/3",
  "已收答 {n}/3": "Received {n}/3",
  "未发送测试题。": "No prompts were sent.",
  "不再发新题。已发送的请求仍可能计入用量。":
    "Further prompts stopped. Requests sent may still count toward usage.",
  "完成登录后将自动继续。": "Continues automatically after sign-in.",
  "读取模型列表不会发题。": "Reading the model list sends no prompts.",
  "请在模型列表中选择要检测的型号。":
    "Choose the model to check from the list.",
  "分三次新建对话，每次发一道数字题。收齐回答后在本机比对。":
    "Sends one number prompt in each of three fresh chats, then compares the replies locally.",
  "可以离开此页，返回后继续查看。":
    "You can leave this page and return to check progress.",
  自动检测数字指纹: "Automatic digit test",
  自动检测分词器: "Automatic tokenizer test",
  "自动检测 TraceOne": "Automatic TraceOne test",
  "如果参考库中没有该型号，会跳过 TraceOne。":
    "TraceOne is skipped for models outside the reference set.",
  每日自动复测上限: "Daily automatic limit",
  "请至少选择一项自动检测。": "Select at least one automatic test.",
  "自动复测每天最多发送 {n} 次请求。":
    "Automatic retests will send up to {n} requests per day.",
  今日自动复测: "Automatic retests today",
  "使用 Codex 订阅，最多发送 15 次请求。":
    "This retest uses up to 15 requests on your Codex subscription.",
  "复测提交失败。请检查型号和队列。":
    "Could not submit. Check the model and queue.",
  数字与品牌: "Numbers and brands",
  "有效数字 {n}/48": "In-range numbers {n}/48",
  "缺一项，按其余选择比对": "One missing pair · matched on the other choices",
  "无法解析答卷，请检查 48 对数字与品牌的格式。":
    "Cannot parse the response. Check the 48 number and brand pairs.",
  "该型号不在 TraceOne 参考库中，本次跳过。":
    "Skipped because this model is outside the TraceOne reference set.",
  "TraceOne 参考库不可用。": "The TraceOne reference set is unavailable.",
  "证据不足，未匹配到已知型号。":
    "Insufficient evidence to match a known model.",
  "结果仅适用于这份独立答卷，不代表之前回复的型号。":
    "This check applies only to the separate challenge response. It cannot identify a previous reply.",
  跨次对照: "Across retests",
  "前后各 5 组的数字分布差异 {v} bit，置换尾部比例 {p}。":
    "Number fingerprint divergence between two sets of 5 retests is {v} bits. Permutation tail fraction {p}.",
  "差异越大、尾部比例越小，变化越明显。仅供复核，不能单独确认换模。":
    "A larger difference and smaller tail fraction suggest a change. This alone cannot confirm model substitution.",
  "同型号、同版本已积累 {n}/10 组数字结果。":
    "Number results for this model and version · {n}/10 sets.",
  "分词器与上次有效识别不同。":
    "The tokenizer differs from the previous reliable check.",
  "分词器与上次有效识别一致。":
    "The tokenizer matches the previous reliable check.",
  "一题 48 对，离线比对 {n} 款型号":
    "48 pairs in one challenge · compare {n} models offline",
  "在独立的 Codex Low 对话中粘贴题面，关闭工具和搜索。只把返回的 JSON 数组贴到下方。":
    "Use a fresh Codex Low conversation with tools and search off. Paste only the returned JSON array below.",
  固定题面: "Fixed prompt",
  数字与品牌答卷: "Number and brand response",
  "本机比对 TraceOne": "Run TraceOne locally",
  清空答卷: "Clear response",
  "本机比对失败，请检查参考库和星鉴服务。":
    "Local check failed. Check the reference set and the Startrace service.",
  参考型号: "Reference models",
  "比对过程不发题、不保存答卷。自行向模型发题会消耗该渠道额度。":
    "Local scoring sends no prompts and saves no response. Asking a model separately uses its quota.",
  "TraceOne 暂不可用，可检查安装目录中的参考库。":
    "TraceOne is unavailable. Check the reference files in the installation folder.",
  首次记录: "First observed",
  指纹变化: "Backend ID changed",
  回到已见指纹: "Returned to an earlier ID",
  查看回执: "View receipt",
  等待首条终稿回执: "Waiting for a final response receipt",
  "{n} 条终稿回执中，{k} 条有可用指纹":
    "{k} of {n} final receipts have a usable ID",
  "{n} 次变化": "{n} changes",
  "仅对照本轮监测中最近 500 条回执。同一请求和响应型号下，缺失值跳过，回切也记录。":
    "Up to 500 recent receipts from this monitoring period. IDs are compared within each requested and returned model pair. Gaps are skipped and returns are recorded.",
  "{n} 条回执的标识冲突，已排除。":
    "{n} receipts excluded due to conflicting IDs.",
  "{n} 条指纹无法归入单一型号，未计入变化。":
    "{n} IDs lack a clear model pair and are excluded from change counts.",
  实验类型: "Test type",
  闭卷题库: "Knowledge",
  数字指纹: "Number fingerprint",
  "输入 {input} · 输出 {output} token":
    "{input} input · {output} output tokens",
  "回执入口已配置。请从托盘完全退出 Codex，再用原图标打开。":
    "Receipt setup is ready. Quit Codex from the system tray and reopen it with the usual icon.",
  "正在监听 Codex 回执": "Listening for Codex receipts",
  "未接入回执。可在星鉴安装目录运行 Codex-Receipts.cmd。":
    "Receipts are not connected. Run Codex-Receipts.cmd in the Startrace folder.",
  "回执入口需修复。请运行 Codex-Receipts.cmd 撤销后重新设置。":
    "Repair needed. Run Codex-Receipts.cmd to remove and set up receipts again.",
  复测队列: "Retests",
  后端指纹: "Backend ID",
  后端指纹存在冲突: "Conflicting backend IDs",
  "未获取到后端指纹，无法直接核对同名变更。":
    "No backend fingerprint available. Changes under the same name cannot be checked directly.",
  按回复特征独立比对: "Based on reply features alone",
  "服务端返回的配置标识，单独变化不能证明换模。":
    "A configuration ID from the service. A change alone cannot prove a model switch.",
  新后端指纹: "New backend ID",
  型号连续不符: "Repeated model ID mismatch",
  行为指纹连续偏离: "Repeated behavior mismatch",
  "回复特征异常 · 数字复测": "Unusual reply · Numeric retest",
  "先复测，再提醒": "Confirm before alerting",
  "发现新后端指纹或型号连续不符时，按下面勾选的项目复测。": "A new backend ID or repeated model mismatch runs the checks selected below.",
  "回复特征异常时只发 3 道数字题，共用每日上限。结果稳定且与请求型号不符才提醒。": "An unusual reply runs three numeric prompts within the daily limit. A stable mismatch with the requested model triggers an alert.",
  "自动复测或数字指纹已关闭，暂停筛查。": "Screening is paused. Enable automatic retests and numeric checks to resume.",
  "请先开启后台监控、型号回执、回复指纹分析和变化监测。": "Enable background monitoring, model receipts, fingerprint analysis and change detection.",
  "今日额度已用完，不会补测旧回复。": "Daily limit reached. Older replies will not start a test later.",
  "没有独立数字参照的型号会跳过。服务端直接回报不符仍会提醒。": "Models without a distinct numeric reference are skipped. Server-reported mismatches still trigger direct alerts.",
  复测相符: "Retest matched",
  "今日已筛查 {n} 条回复": "Replies screened today · {n}",
  "达到上限，跳过 {n} 次复测": "Skipped at the daily limit · {n}",
  "缺少独立参照，跳过 {n} 次": "Skipped without a distinct reference · {n}",
  "已有复测，跳过 {n} 次": "Skipped during another retest · {n}",
  复测不符: "Retest mismatch",
  证据不足: "Inconclusive",
  "连续两条回复偏向同一候选，触发数字复测。": "Two replies favored the same alternative, triggering a numeric retest.",
  "本条回复的特征超出常见范围，触发数字复测。": "An unusual reply triggered a numeric retest.",
  "答卷或参照不足以确认差异，本次不提醒。": "The answers or references were inconclusive. No alert was sent.",
  手动发起: "Manual",
  待复测: "Queued",
  已排期: "Scheduled",
  复测中: "Testing",
  复测完成: "Complete",
  部分完成: "Partial",
  复测失败: "Failed",
  "未找到可用的 Dubias 参考库。": "The Dubias reference bank is unavailable.",
  "未找到可用的官方 Codex CLI，请检查安装与登录状态。":
    "Official Codex CLI unavailable. Check installation and sign-in.",
  "后台监测暂停，请检查监控和隐私设置。":
    "Monitoring is paused. Check monitoring and privacy settings.",
  "上次复测中断。": "The last retest was interrupted.",
  "CLI 请求失败，请检查型号、登录状态和订阅额度。":
    "CLI request failed. Check the model, sign-in and subscription quota.",
  "未收到可解析的回答。": "The response could not be parsed.",
  "复测超时。": "Retest timed out.",
  "今日自动复测已达上限。": "Today's automatic retest limit has been reached.",
  "当前授权或采集设置不允许发送请求。":
    "Current permissions or collection settings prevent requests.",
  "暂时无法发起请求。": "Requests are unavailable.",
  "有效样本不足。": "Too few valid samples.",
  "多次请求的回执不一致，无法合并判断。":
    "Responses reported inconsistent IDs. No combined verdict is available.",
  "有效回答 {n}/3": "{n}/3 valid",
  "已解析 {n}/3": "{n}/3 parsed",
  "数列特征异常，无法给出可靠排名。":
    "Atypical number sequences. A ranking would be unreliable.",
  "仅显示参考排名，暂无可用的库内占比。":
    "Only rankings are available for these samples.",
  "百分比只在库内候选间分配。未收录的型号也可能与首选相似。":
    "Shares are relative to this bank. Unlisted models may also resemble the top candidate.",
  "逐题剔除后，首选不稳定。以下排名仅供参考。":
    "The leader is not consistent when one answer is left out. Treat this ranking as tentative.",
  "检测到重复数字序列。请核对三份答卷，以下排名仅供参考。":
    "Repeated number sequences detected. Check all three answers. Treat this ranking as tentative.",
  "换题会清空这三组回答。确认换题吗？":
    "Replace the prompts and clear all three responses?",
  "数字题生成失败。": "Could not generate prompts.",
  "正在生成数字题…": "Generating prompts…",
  三组数字题: "Three number prompts",
  换一组题: "New prompts",
  "用同一型号开三个空白对话，每个对话发一道题。关闭搜索和代码工具，只粘贴模型输出的数字。":
    "Start three fresh chats with the same model. Send one prompt per chat with search and code tools off. Paste only the numbers.",
  "第 {n} 组": "Set {n}",
  "目标 {n} 个整数": "Target {n} integers",
  "复制第 {n} 道数字题": "Copy prompt {n}",
  复制题面: "Copy prompt",
  查看题面: "Show prompt",
  "数字题 {n}": "Prompt {n}",
  "粘贴第 {n} 组数字": "Paste numbers for set {n}",
  "解析到 {n} 个整数": "{n} integers parsed",
  本地比对: "Local comparison",
  "已填 {n}/3": "{n}/3 entered",
  "根据数值、尾数和排列顺序匹配 Dubias 样本。比对不调用模型。":
    "Compare values, last digits and sequence patterns with Dubias samples. No model calls when scoring.",
  "未能评分。请检查三组数字与题面是否对应，题面过期时请换题。":
    "Cannot score. Match each response to its prompt or get new prompts if expired.",
  已完成比对: "Comparison complete",
  比对数字指纹: "Compare fingerprints",
  分词器检测: "Tokenizer check",
  "前后对照未通过，分词器暂不能确认。":
    "The baseline check failed. The tokenizer is unconfirmed.",
  "未取得有效的输入 token 数，无法核对分词器。":
    "No valid input token count. The tokenizer is unconfirmed.",
  "不同题目的输入 token 数没有变化，无法核对分词器。":
    "Input counts stayed constant across prompts. The tokenizer is unconfirmed.",
  "可用请求次数太少，无法核对分词器。":
    "Too few requests available to check the tokenizer.",
  "有效对照太少，无法核对分词器。":
    "Too few valid comparisons to check the tokenizer.",
  "分词器检测需要请求的输入 token 计数。在复测队列发起订阅复测时一并检测，结果独立显示。":
    "Tokenizer checks require input token counts. Subscription retests include this check and show its result separately.",
  复测授权: "Permissions",
  自动复测已开: "Automatic",
  仅手动发起: "Manual only",
  仅记录: "Log only",
  "星鉴通过本机 Codex CLI 发送测试题，不附带聊天记录。每组最多发送 15 次请求，使用 Codex 订阅额度。":
    "Startrace sends test prompts through your local Codex CLI without chat history. Each retest uses up to 15 requests on your Codex subscription.",
  "允许使用 Codex 订阅复测": "Use my Codex subscription for retests",
  发现异常时自动复测: "Retest automatically on anomalies",
  "出现新后端指纹、型号连续不符或回复特征持续偏离时，星鉴会自动复测。已有待测项需自行启动。":
    "Startrace retests new backend IDs, repeated model mismatches and persistent changes in reply patterns. Start earlier pending tests yourself.",
  "{sets} 组": "{sets}",
  确认自动复测: "Allow automatic retests",
  确认手动复测: "Allow manual retests",
  关闭复测授权: "Revoke access",
  取消更改: "Discard edits",
  "首选 {name}": "Top match {name}",
  "已调用 {n} 次": "{n} calls",
  查看触发回复: "View original reply",
  复测此项: "Retest this entry",
  "完成后此处自动更新。": "Results will appear here automatically.",
  "{n} 次短请求": "{n} short requests",
  尚未识别: "Unidentified",
  "暂不能与请求型号核对。": "Cannot compare with the requested model yet.",
  "分词器与请求型号相符。": "Tokenizer matches the requested model.",
  "分词器与请求型号不符。": "Tokenizer differs from the requested model.",
  "多个型号可能共用分词器。此结果不参与数字排名。":
    "Models can share a tokenizer. This check does not affect the ranking.",
  数字指纹与分词器复测: "Number and tokenizer retests",
  "复测会向 Codex 发送新题，无法确认过去的回复由哪个模型生成。":
    "Retests send new prompts to Codex and cannot identify the model behind a past reply.",
  指定型号复测: "Retest a model",
  输入完整型号: "Full model ID",
  开始复测: "Start retest",
  "已提交，请查看复测记录。": "Submitted. See retest history.",
  复测记录: "Retest history",
  还没有复测记录: "No retests yet",
  "触发后，这里会列出型号、原因、调用次数及检测结果。":
    "Each entry will show the model, reason, request count and results.",
  "{n} 个型号": "{n} models",
  "{n} 份样本": "{n} samples",
  "{n} 类分词器": "{n} tokenizer classes",
  "复测状态更新失败，已有数据可能过期。":
    "Refresh failed. This status may be out of date.",
  "正在读取参考库…": "Loading reference bank…",
  "授权设置未保存。请刷新状态后再试。":
    "Permissions not saved. Refresh the status and try again.",
} as const;
