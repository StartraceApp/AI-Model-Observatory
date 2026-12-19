"""Pre-registered independent writing tasks. Each blank line separates a fold."""

DEVELOPMENT = """
list-reset|解释为什么 Python 函数把空列表写成默认参数后，第二次调用会看见第一次留下的项。给一个小修正和验证办法。
museum-label|给社区展览写一块说明牌。展品是一张三十年前的车票，票面只有日期、票价和线路编号；要让小学生也读得懂。
queue-window|In English, suggest how a café can estimate lunchtime queue delays using only a notebook and a wall clock. Include one limitation.
map-scale|In English, walk a student through the distance between two stops 7.5 cm apart on a map at 1:40000. Explain your units.
dry-run|给中文同事解释命令行 Dry run 和 Apply 的区别。保留英文术语，并写一句英文提示词，说明何时会改动文件。
support-note|Write a short English support note and a Chinese subject line. The customer can upload a photo, but the preview appears only after reopening the draft.

timezone|约线上会议时同事一方用当地时间，一方用 UTC。用一个你自选的例子说明怎样写邀请才不容易弄错。
thin-soup|煮了一锅蔬菜汤，味道偏淡又不想直接加很多盐。解释两种可以分别尝试的调整和各自的效果。
sorted-insert|In English, explain the cost of inserting a new entry into the middle of a sorted array. Relate the lookup and movement costs to one practical case.
field-invite|Write an English invitation to volunteers for a bird count on Saturday. Arrival is 07:30, binoculars are optional, and rain cancels the event.
csv-blank|用中英混排说明 CSV 文件中的 empty string 和 missing value。写一个小例子，再附一句简短的 English import tip。
dashboard-copy|Write a bilingual note for a bar chart whose y-axis starts at 80. Explain in English what it emphasizes, then give a Chinese annotation for readers.

double-click|一个表单连续点两次“提交”会出现两条订单。供项目同事讨论，解释可能的原因，并给出能验证修复的测试办法。
night-train|写一段给第一次坐夜间卧铺旅客的建议。假设站台不报车厢位置，乘客有一个小行李箱，清晨要下车。
rounding|In English, explain to a cashier why rounding each item can produce a different total from rounding once at the end. Give an example.
rain-gauge|In English, describe how to compare two homemade rain gauges without assuming either one is accurate.
api-page|给开发同事一份中英混排的小结：一个 API 由 offset pagination 改为 cursor pagination。说出客户端需要改什么，并附英文交付说明。
handoff-map|Write an English handoff note and two Chinese map labels for a campsite whose water tap moved from the gate to the kitchen.

tag-search|给读书会设计一个便于查找的书评标签办法。要能同时查体裁和适合人群，并说明怎样解决标签太多的问题。
paint-test|两种墙面漆在商店灯光下看起来相同。写一段给租客的说明，怎样在真正使用前比较它们。
invalid-date|In English, write a code review comment for an import job that silently changes impossible dates to today. Suggest a safer behavior and a test.
stage-update|Write an English progress note for the stage manager: sound checks passed, the main curtain sticks twice in ten trials, and rehearsal opens at noon.
read-permission|用中英混排解释共享文件夹的 Viewer、Editor、Owner。给一个容易选错权限的场景和一句英文界面提示。
train-platform|Draft a bilingual station announcement for a platform change, from 2 to 5. Explain where passengers with large bags can find the lift.

csv-repeat|同一个通讯录文件重复导入会出现重复的人。用一个简单例子说明怎样选择匹配键，哪些同名情况要留给用户决定。
ice-tray|有两个大小不同的冰格。给小学生设计一个公平的小实验，比较小冰块和大冰块在同一杯水里融化的情况。
merge-policy|In English, explain a merge conflict to a product designer. Use an example where choosing just one side would discard something useful.
shared-budget|In English, draft a note to roommates about splitting a shared internet bill when one moves out halfway through the month. Choose and justify a rule.
search-ui|一个搜索框会返回 No results、Still loading 和 Offline 三种状态。用中英混排给设计同事说明每种状态应该给用户什么下一步。
packing-slip|Write one English paragraph and a Chinese reminder for a packing slip: two fragile jars ship separately and the receipt is in the outer box.

stale-display|网页显示的库存数字偶尔要刷新两次才更新。仅根据这个现象，给开发同事拟定一个区分缓存与延迟写入的排查顺序。
class-notes|小组笔记写得很多但考前很难复习。为三个人的学习小组写一段可实际执行的整理建议。
graph-path|In English, explain when a shortest path measured in stops differs from the fastest path measured in time. Use a small transit example.
shared-counter|In English, write a calm update to a community kitchen about a fridge door left open. State what is known, what is being checked, and the next update time.
build-artifact|给新同事解释 source tree、build artifact、release 三个概念之间的关系。中英混排，最后用一句英文检查理解。
lamp-manual|Write a bilingual quick-start note for a reading lamp. A tap switches it on, a long press adjusts brightness, and settings persist after power-off.

backup-calendar|给小工作室设计一个每月一次的备份恢复演练。说明该挑什么样本，以及怎样写下这次演练的结果。
fabric-care|给买了第一条羊毛围巾的人写一段日常收纳说明，解释为什么所选的两步有帮助。
regex-review|In English, explain why a regular expression that looks convincing can still accept invalid email addresses. Give a testing strategy, not one giant expression.
park-choice|In English, advise a parent choosing between two playgrounds for a rainy afternoon. One has shelter but no toilets; the other is closer and exposed.
perf-trace|用中英混排解释 profiling 中 wall time 和 CPU time 的区别，用一个等待磁盘的情景说明，让同事能看懂表格。
shift-change|Write an English shift note and a short Chinese action item. A conveyor ran smoothly at half speed, but the label sensor still missed three packages.

seating-plan|周末讲座需要给行动不便的听众、普通听众和工作人员分配座位。给组织者说明你的安排和临时加座的办法。
format-code|同事的格式化工具会改动不相关的文件。给仓库维护者说明如何用一个小例子复现，并怎样限制影响范围。
odds-even|In English, explain why the sum of two odd integers is always even. Give both an intuitive picture and a short algebraic argument.
receipt-dispute|Write a polite English note asking a shop to check a receipt. The shelf lists 8 units, the receipt lists 9, and the customer kept a photo.
profile-flag|用中英混排给产品同事说明 Feature flag 与用户设置的不同，并给出一个应使用两者之一的具体例子。
meeting-terms|Translate “We can revisit the decision once the measurements are in” into Chinese, retaining the English sentence and discussing its tone briefly.
"""

BLIND = """
pollen-board|学校气象角要向学生解释为什么不同小组在校园不同地点数到的花粉不一样。设计一次有可比性的观察，并解释结果能说明什么。
quote-parser|一段程序逐行切割带引号的多行字段，导致一条记录变成两条。给团队写一份定位说明，举一个最小输入并说明正确结果。
lunar-phase|In English, explain the difference between a moon phase and a lunar eclipse to a curious ten-year-old using one ordinary object as a model.
recital-run|In English, write a short brief for a piano recital host: a performer is delayed, the second piece can move first, and the audience should get a clear update.
checksum-ui|用中英混排说明 Verify checksum 成功与失败各代表什么，并给安装器各写一句简短的英文结果文案。
garden-log|Write an English field note and a short Chinese follow-up question. A greenhouse sensor registered high humidity before dawn but the leaves looked dry at noon.

mural-measure|要在不规则外墙上画一幅壁画，只有卷尺和方格纸。解释如何估算需要上色的面积，并标明可能的误差来源。
scheduler-idle|某定时任务只有电脑处于睡眠状态时才会错过。请给团队写出可验证的复现条件和一种补跑方案。
instrument-case|In English, explain why a violin should rest before opening its case after moving from a very cold car into a warm hall.
erratum|Draft an English correction for a newsletter. Yesterday's issue reversed the two finalists' hometowns; their scores and the outcome were correct.
palette-contrast|给设计同事用中英混排解释 Color contrast 和 Color blindness 的区别，写一句建议放在哪一处用文字或图形补充颜色。
reservoir-walk|Write an English guidebook paragraph followed by a Chinese navigation tip. A reservoir loop now bypasses a closed footbridge via a signed gravel path.

lift-order|楼里只有一部货梯，送货和清洁都想在早八点使用。请安排一周试行办法，说明记录什么才知道冲突是否减少。
float-compare|两次计算打印出来都是 0.30，但程序比较结果为不相等。用一段简要技术说明解释观察、验证方法和适合的修复边界。
sound-echo|In English, explain why a handclap produces a clear echo in one courtyard but sounds dull in another. Suggest one simple comparison.
studio-tickets|Write an English message for a pottery studio: six of twenty booked places are unused, the waiting list is full, and a new reminder will start next week.
orphan-file|用中英混排说明系统提示 Orphaned attachment 的含义。设计一个不会误删附件的处理流程，并写一句英文确认文案。
seed-catalog|Translate “Sow sparingly; thin after the second pair of leaves appears” into Chinese. Include the English original and briefly explain one gardening term.

reheating-plan|食堂新换了保温箱，想比较上层和下层餐盒保温效果。写一份便于食堂人员执行的小实验，说明应控制的条件。
slow-chart|页面滚动流畅，只有打开大型折线图后拖动窗口才变慢。给前端同事提一套最小验证步骤，区分重复绘制与数据计算。
zero-index|In English, explain a fencepost counting mistake using numbered seats in a theatre. Give an example and a quick check.
archive-label|Write an English label for an archive display. There are two conflicting dates on the back of the same photograph and no surviving witness.
patch-version|用中英混排给维护同事解释 Deprecation warning、Removal date 和 Migration path，设计一句英文迁移提醒。
choir-audio|Write an English note and a concise Chinese heading for choir members. The practice track mutes the alto line in verse two intentionally so singers can test their part.
"""
