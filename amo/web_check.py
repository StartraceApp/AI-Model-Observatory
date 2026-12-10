"""Interactive local checklist. No browser control, network to model services or raw export."""

import json
import time
from pathlib import Path

from .field_audit import audit
from .storage import now


def run(store):
    from .cli import PORT, ROOT, managed, running

    ext = ROOT / "extension" / "dist"
    if (
        PORT != 18765
        or not (ext / "manifest.json").exists()
        or not running()
        or not managed()
    ):
        raise SystemExit("请先使用 Start.cmd 启动本机 18765 服务，并检查扩展构建。")
    with store.db() as db:
        settings = store.settings(db)
    if (
        not settings["capture_enabled"]
        or settings["save_raw"]
        or settings["store_vectors"]
        or settings["active_enabled"]
    ):
        raise SystemExit("现场验收前请开启本地接收，关闭主动测试、原文和向量保存。")
    print("本工具只检查本机数据库，不会打开浏览器、启用采集或发送问题。")
    print(
        "仅在适用协议允许自动观测时继续。扩展可能读取其他已打开的 ChatGPT 页面。请先关闭无关页面。"
    )
    print("在浏览器扩展管理页加载下方已解压目录，已安装则重新加载。")
    print(ext)
    choice = (
        input("需要新的本机配对码请输入 P，已配对按回车，退出请输入 Q。")
        .strip()
        .lower()
    )
    if choice == "q":
        return
    if choice == "p":
        print("仅填入 AMO 扩展，五分钟有效，请勿分享", store.pairing())
    print(
        "按回车开始等候，然后在扩展中开启观测并刷新目标页。请保持提问分析关闭，正常使用一次，结束后停止观测。"
    )
    input()
    since = now()
    deadline = time.monotonic() + 900
    previous = None
    while True:
        result = audit(store.path, since=since)
        counts = result["counts"]
        summary = (
            result["messages"],
            result["dom_sse_join"],
            result["sse_reported"],
            result["live_final_sse_with_report_and_ordered_timing"],
            result["privacy"]["rows_with_raw"],
        )
        if summary != previous:
            print(
                f"本次消息 {summary[0]} · 流关联 {summary[1]} · 流报告 {summary[2]} · "
                f"完整计时及报告 {summary[3]} · 存有原文 {summary[4]}",
                flush=True,
            )
            previous = summary
        if summary[4] or result["privacy"]["save_raw_now"]:
            raise SystemExit("检测到原文设置或记录，请暂停采集并核查。")
        if summary[3] or time.monotonic() >= deadline:
            break
        time.sleep(2)
    folder = Path(store.root) / "audits"
    folder.mkdir(exist_ok=True)
    target = folder / ("chatgpt-" + since.replace(":", "-") + ".json")
    target.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf8")
    print("脱敏报告", target)
    print("采集路径", counts["path"], "缺口", counts["gaps"])
    print("请关闭扩展观测，人工核对页面与消息。采集端声明不能独立证明来源。")
    if not summary[3]:
        raise SystemExit(
            "本次未取得同时具有流报告和完整计时的最终回复。可用 amo.cmd audit 复查后续记录。"
        )
