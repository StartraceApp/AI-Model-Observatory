import { useEffect, useRef, useState } from "react";
import { useI18n } from "./i18n";

type Mode = "starting" | "live" | "polling" | "offline" | "expired";

export function usePanelConnection(
  token: string,
  offset: number,
  reload: () => Promise<unknown>,
) {
  const { locale } = useI18n();
  const [mode, setMode] = useState<Mode>("starting");
  const retry = useRef(() => {});
  const [retrying, setRetrying] = useState(false);

  useEffect(() => {
    if (location.protocol !== "http:" || location.hostname !== "127.0.0.1") {
      setMode("offline");
      retry.current = () => location.reload();
      return;
    }
    const url = "ws://" + location.host + "/api/live";
    let socket: WebSocket | undefined;
    let deadline: number, timer: number;
    let stopped = false,
      polling = false,
      reachable = false;
    let reading = false,
      queued = false;

    function disconnect() {
      clearTimeout(deadline);
      const old = socket;
      socket = undefined;
      old?.close();
    }

    function stop() {
      stopped = true;
      clearInterval(timer);
      disconnect();
    }

    // Only an authenticated HTTP response can distinguish a rejected socket
    // (including close code 1008) from an expired dashboard session.
    async function refresh() {
      if (stopped) return;
      if (reading) {
        queued = true;
        return;
      }
      reading = true;
      try {
        await reload();
        if (stopped) return;
        reachable = true;
        setMode(polling ? "polling" : "live");
      } catch (error) {
        if (stopped) return;
        reachable = false;
        if ((error as { status?: number })?.status === 401) {
          stop();
          setMode("expired");
        } else setMode("offline");
      } finally {
        reading = false;
        if (!stopped) setRetrying(false);
        if (queued && !stopped) {
          queued = false;
          void refresh();
        }
      }
    }

    function fallback() {
      disconnect();
      if (polling) return;
      polling = true;
      void refresh();
    }

    function connect() {
      if (stopped || socket) return;
      try {
        const channel = new WebSocket(url);
        socket = channel;
        const lost = () => {
          if (socket === channel) fallback();
        };
        deadline = window.setTimeout(lost, 8000);
        channel.onclose = channel.onerror = lost;
        channel.onopen = () => {
          if (socket !== channel) return;
          if (channel.url !== url) return lost();
          channel.send(token);
        };
        channel.onmessage = (event) => {
          if (socket !== channel) return;
          try {
            const { changed } = JSON.parse(event.data);
            if (typeof changed !== "boolean") return lost();
            // The server sends an update or a heartbeat every 15 seconds.
            clearTimeout(deadline);
            deadline = window.setTimeout(lost, 35000);
            if (polling || changed) void refresh();
            polling = false;
          } catch {
            lost();
          }
        };
      } catch {
        fallback();
      }
    }

    setMode("starting");
    setRetrying(false);
    retry.current = () => {
      if (stopped) return location.reload();
      connect();
      void refresh();
    };
    timer = window.setInterval(() => {
      if (polling || !reachable) retry.current();
    }, 5000);
    retry.current();
    return stop;
  }, [token, offset]);

  const en = locale === "en";
  const message = {
    starting: "",
    live: "",
    polling: en
      ? "Live updates paused. Refreshing every 5 seconds. Settings are available."
      : "实时推送中断，已改为每 5 秒刷新。设置仍可使用。",
    offline: en
      ? "Cannot reach Startrace. Retrying automatically. Double-click Start.cmd if the service is stopped."
      : "正在重连本机星鉴。若服务未启动，请双击 Start.cmd。",
    expired: en
      ? "Pairing expired. Double-click Start.cmd to reconnect."
      : "配对已失效，请双击 Start.cmd 重新连接。",
  }[mode];
  return {
    connected: mode === "live" || mode === "polling",
    polling: mode === "polling",
    notice: message ? (
      <div role="status" className="panel-connection">
        <span>{message}</span>
        <button
          type="button"
          disabled={retrying && mode !== "expired"}
          aria-busy={retrying && mode !== "expired"}
          onClick={() => {
            setRetrying(true);
            retry.current();
          }}
        >
          {retrying && mode !== "expired"
            ? en
              ? "Reconnecting…"
              : "正在重连…"
            : en
              ? "Retry now"
              : "立即重试"}
        </button>
      </div>
    ) : null,
  };
}
