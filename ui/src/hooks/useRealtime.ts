import { useEffect } from "react";
import { api, wsUrl } from "../lib/api";
import { startEventStream, type StreamEvent } from "../lib/eventStream";
import type { RequestState } from "../lib/types";
import { useAvatarStore } from "../store/avatar";
import { useChatStore } from "../store/chat";
import { useSystemStore } from "../store/system";
import { useUiStore } from "../store/ui";

const text = (data: Record<string, unknown> | undefined, key = "text") =>
  String(data?.[key] ?? "");

const compactParams = (value: unknown): string => {
  if (!value || typeof value !== "object") return "";
  try {
    const json = JSON.stringify(value);
    return json.length > 320 ? `${json.slice(0, 320)}…` : json;
  } catch {
    return String(value);
  }
};

export function useRealtime() {
  useEffect(() => {
    const handle = (event: StreamEvent) => {
      const chat = useChatStore.getState();
      const system = useSystemStore.getState();
      const ui = useUiStore.getState();
      const avatar = useAvatarStore.getState();
      const data = event.data || {};
      const requestId = typeof data.request_id === "string" ? data.request_id : null;
      const lifecycle = event.type.startsWith("turn.");
      if (chat.activeRequest && ["chat.status", "voice.state"].includes(event.type) &&
          requestId !== chat.activeRequest.request_id) return;
      if (!lifecycle && requestId && chat.cancelledRequests.includes(requestId) &&
          !["confirm.resolved", "tool.finished"].includes(event.type)) return;
      if (!lifecycle && chat.activeRequest && (
        chat.activeRequest.state === "cancelling" ||
        (requestId && requestId !== chat.activeRequest.request_id)
      ) && ["chat.status", "chat.error", "voice.state"].includes(event.type)) return;

      switch (event.type) {
        case "hello":
          chat.setConnection("online");
          system.refreshHealth();
          break;

        case "chat.status": {
          const value = text(data);
          chat.setStatus(value);
          if (!chat.activeRequest && (value === "Готов" || value === "Готова")) chat.setBusy(false);
          if (value === "Говорю...") chat.setVoiceState("speaking");
          else if (value === "Думаю...") chat.setVoiceState("thinking");
          else if (value === "Готов" || value === "Готова") chat.setVoiceState("idle");
          break;
        }

        case "chat.user":
          chat.addServerUser(text(data), requestId || undefined);
          break;

        case "chat.cleared":
          chat.clear();
          break;

        case "chat.assistant":
          chat.addAssistant(text(data), "chat");
          avatar.say(text(data));
          break;

        case "chat.error": {
          const message = text(data) || "Неизвестная ошибка";
          if (!chat.activeRequest) chat.setBusy(false);
          chat.setStatus("Ошибка");
          chat.addChain({ kind: "error", title: "Ошибка", detail: message, status: "error" });
          ui.toast(message, "error");
          break;
        }

        case "turn.started":
          if (requestId) chat.applyRequest(data as unknown as RequestState);
          else chat.setBusy(true);
          chat.addChain({ kind: "turn", title: "Ход диалога", status: "running" });
          break;

        case "turn.completed": {
          if (requestId) {
            const matches = !chat.activeRequest || chat.activeRequest.request_id === requestId;
            chat.applyRequest(data as unknown as RequestState);
            if (!matches) break;
          } else {
            chat.setBusy(false);
            chat.setStatus("Готова");
          }
          chat.resolveChain("turn", "ok", `готово за ${String(data.duration_ms ?? "—")} мс`);
          const reply = text(data, "reply");
          if (!requestId && reply) chat.ensureAssistant(reply);
          system.refreshSessions();
          break;
        }

        case "turn.cancelling":
        case "turn.cancelled":
        case "turn.failed":
          if (requestId) {
            const matches = !chat.activeRequest || chat.activeRequest.request_id === requestId;
            chat.applyRequest(data as unknown as RequestState);
            if (matches && event.type !== "turn.cancelling") {
              chat.resolveChain("turn", event.type === "turn.failed" ? "error" : "info",
                event.type === "turn.failed" ? "Ошибка" : "Запрос отменён");
            }
          }
          break;

        case "voice.state": {
          const state = String(data.state || "idle") as
            | "idle"
            | "listening"
            | "speaking"
            | "thinking";
          chat.setVoiceState(state);
          break;
        }

        case "tool.started": {
          const action = String(data.action || "инструмент");
          chat.setStatus(`Инструмент: ${action}`);
          chat.addChain({
            kind: `tool:${action}`,
            title: action,
            detail: compactParams(data.params),
            status: "running",
          });
          chat.resolveChain("status", "ok");
          break;
        }

        case "tool.finished": {
          const action = String(data.action || "инструмент");
          const ok = data.ok !== false;
          chat.resolveChain(
            `tool:${action}`,
            ok ? "ok" : "error",
            ok
              ? `${String(data.duration_ms ?? "—")} мс · ${compactParams(data.result)}`
              : String(data.error || "ошибка инструмента"),
          );
          if (!ok) ui.toast(`Инструмент ${action}: ${String(data.error || "ошибка")}`, "error");
          break;
        }

        case "hitl.request":
          chat.addChain({
            kind: "hitl",
            title: `Нужно подтверждение: ${String(data.action || "")}`,
            detail: String(data.reason || ""),
            status: "info",
          });
          ui.toast("Lyci ждёт подтверждения действия", "info");
          break;

        case "confirm.request":
          if (Number(data.expires_at) * 1000 <= Date.now()) break;
          ui.setConfirm({
            id: String(data.id || ""),
            action: String(data.action || "действие"),
            target: String(data.target || ""),
            preview: String(data.preview || ""),
            expires_at: Number(data.expires_at),
          });
          break;

        case "confirm.resolved":
          ui.dismissConfirm(String(data.id || ""));
          break;

        case "search.result":
          chat.addChain({
            kind: "search",
            title: `Веб-поиск: ${String(data.query || "")}`,
            detail: data.ok ? "выдача получена" : "поиск не удался",
            status: data.ok ? "ok" : "error",
          });
          break;

        case "proactive.message": {
          chat.addAssistant(text(data), "proactive");
          avatar.say(text(data));
          chat.addChain({
            kind: "proactive",
            title: "Проактивное сообщение",
            detail: text(data),
            status: "info",
          });
          system.refreshSessions();
          break;
        }

        case "realtime.text":
          chat.addAssistant(text(data), "realtime");
          avatar.say(text(data));
          chat.addChain({
            kind: "realtime",
            title: "Realtime",
            detail: text(data),
            status: "info",
          });
          break;

        case "proactive.state":
        case "realtime.state":
          system.refreshHealth();
          break;

        case "avatar.emotion": {
          const emotion = String(data.emotion || "neutral");
          if (
            emotion === "happy" ||
            emotion === "angry" ||
            emotion === "surprised" ||
            emotion === "neutral"
          ) {
            avatar.setEmotion(emotion);
          }
          break;
        }

        case "memory.changed":
          system.refreshProfile();
          window.dispatchEvent(new CustomEvent("lyci:memory"));
          break;

        case "settings.changed":
          window.dispatchEvent(new CustomEvent("lyci:settings"));
          break;

        case "automation.fired":
          chat.addChain({
            kind: "automation",
            title: `Триггер: ${String(data.trigger || "")}`,
            status: "info",
          });
          break;

        case "hitl.resolved":
          window.dispatchEvent(new CustomEvent("lyci:automation"));
          chat.addChain({
            kind: "hitl-result",
            title: data.status === "expired"
              ? "Подтверждение больше не действует"
              : data.approved ? "Действие подтверждено" : "Действие отклонено",
            detail: compactParams(data.result),
            status: "info",
          });
          break;

        default:
          break;
      }
    };

    const stream = startEventStream({
      snapshot: async (signal) => {
        let recoveredRequest: RequestState | null = null;
        const previous = useChatStore.getState().activeRequest;
        const snapshot = await api.state(signal);
        if (previous && previous.request_id !== snapshot.active_request?.request_id) {
          try {
            recoveredRequest = await api.requestState(previous.request_id, signal);
          } catch {
            // An unavailable state is uncertainty, never a reason to resend.
          }
        }
        return { ...snapshot, recovered_request: recoveredRequest };
      },
      open: (session, after) => new WebSocket(wsUrl(session, after)),
      connection: (status) => useChatStore.getState().setConnection(status),
      event: handle,
      restore: (snapshot) => {
        useChatStore.getState().restore(snapshot);
        if (snapshot.recovered_request && !snapshot.active_request) {
          useChatStore.getState().applyRequest(snapshot.recovered_request);
        }
        useUiStore.getState().replaceConfirms(snapshot.confirms);
        handle({ type: "avatar.emotion", data: { emotion: snapshot.emotion } });
        useAvatarStore.getState().clearSubtitle();
        const system = useSystemStore.getState();
        void system.refreshHealth();
        void system.refreshSessions();
        void system.refreshProfile();
        for (const name of ["memory", "settings", "automation"]) {
          window.dispatchEvent(new CustomEvent(`lyci:${name}`));
        }
      },
    });
    const resync = () => stream.resync();
    window.addEventListener("lyci:resync", resync);
    return () => {
      window.removeEventListener("lyci:resync", resync);
      stream();
    };
  }, []);
}
