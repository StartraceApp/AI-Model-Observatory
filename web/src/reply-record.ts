import { useEffect, useState } from "react";
import type { MonitorReport } from "./codex-monitor";
import type { Row } from "./main";

export type RecordLoader = (
  id: string,
  signal: AbortSignal,
  candidate?: string,
) => Promise<Row>;

const copy = {
  loading: "正在读取这条回复的监控结果…",
  waiting: "正在等待这条回复完成采集。结果就绪后会自动显示。",
  paused: "尚无这条回复的记录。后台采集已关闭或暂停，可在设置中查看原因。",
  missing: "尚未找到这条回复的记录。较早的回复可能未被采集，也可能已过保留期。",
  error: "无法读取监控结果。请检查本地服务和监控状态后重试。",
} as const;

// A link can arrive before capture finishes, or long after the reply has left
// recent history. Only the ID from the link may satisfy this lookup.
export function useLinkedReply(
  id: string,
  loadRecord: RecordLoader,
  loadMonitor: (signal: AbortSignal) => Promise<MonitorReport>,
  attempt: number,
  candidate?: string,
) {
  const [record, setRecord] = useState<Row>();
  const [status, setStatus] = useState<keyof typeof copy>("loading");
  const valid = /^[a-f\d]{32}$/i.test(id);
  useEffect(() => {
    if (!valid) return;
    const controller = new AbortController();
    const { signal } = controller;
    let timer: number;
    const deadline = Date.now() + 120_000;
    async function check() {
      try {
        const result = await loadRecord(id, signal, candidate);
        if (result.id !== id) throw Error("Unexpected reply ID");
        if (!signal.aborted) setRecord(result);
      } catch (err) {
        if (signal.aborted) return;
        setRecord(undefined);
        if ((err as { status?: number }).status !== 404) {
          setStatus("error");
          return;
        }
        try {
          const monitor = await loadMonitor(signal);
          if (signal.aborted) return;
          if (!monitor.enabled || monitor.state === "paused") {
            setStatus("paused");
          } else if (monitor.state === "degraded") {
            setStatus("error");
          } else if (Date.now() >= deadline) {
            setStatus("missing");
          } else {
            setStatus("waiting");
            timer = window.setTimeout(check, 5_000);
          }
        } catch {
          if (!signal.aborted) setStatus("error");
        }
      }
    }
    setStatus("loading");
    void check();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [id, valid, attempt, candidate, loadRecord, loadMonitor]);
  return {
    record: valid && record?.id === id ? record : undefined,
    readyToRetry: valid && status !== "loading" && status !== "waiting",
    paused: status === "paused",
    message: valid
      ? copy[status]
      : "回复链接无效。请重新打开对应回复里的链接。",
  } as const;
}
