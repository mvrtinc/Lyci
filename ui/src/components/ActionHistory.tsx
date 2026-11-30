import { useState } from "react";
import { api } from "../lib/api";
import type { ActionTracePayload } from "../lib/types";
import { formatDateTime } from "../lib/format";

const labels: Record<string, string> = {
  proposed: "Действие запланировано", awaiting_approval: "Ожидается разрешение",
  pending: "Запрошено разрешение", approved: "Разрешено", rejected: "Отклонено",
  expired: "Разрешение больше не действует", consumed: "Разрешение использовано",
  running: "Выполнение началось", started: "Выполнение началось", completed: "Выполнено",
  failed: "Ошибка", unknown: "Результат неизвестен — проверьте его перед повтором",
};
export const actionStateLabel = (state: string) => labels[state] || state;

export function ActionHistory({ id }: { id: string }) {
  const [data, setData] = useState<ActionTracePayload | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [open, setOpen] = useState(false);
  const load = async () => {
    setOpen(true); setLoading(true); setError("");
    try { setData(await api.actionTrace(id)); }
    catch (failure) { setError((failure as Error).message); }
    finally { setLoading(false); }
  };
  const events = data ? [...(data.action?.events || []),
    ...data.local.events.filter((event) => event.kind.startsWith("approval."))]
    .sort((a, b) => Date.parse(a.created_at) - Date.parse(b.created_at)) : [];
  return <div className="mt-1 text-[11px] text-dim">
    <button type="button" className="text-accent hover:underline" disabled={loading}
      onClick={() => open ? setOpen(false) : void load()}>
      {loading ? "Загружаю…" : open ? "Скрыть историю" : "История действия"}
    </button>
    {open && <div className="mt-2 space-y-1 rounded-lg border border-line p-2">
      {error && <p role="alert" className="text-danger">{error}</p>}
      {data && <>
        <p>{actionStateLabel(data.action?.state || data.local.actions[0]?.state || "unknown")}</p>
        {events.map((event, index) => <p key={index}>
          {formatDateTime(event.created_at)} · {actionStateLabel(event.kind.split(".").pop() || event.kind)}
        </p>)}
      </>}
    </div>}
  </div>;
}
