import { AlertTriangle, Check, Info, X } from "lucide-react";
import { useUiStore } from "../store/ui";

const icons = {
  info: Info,
  success: Check,
  error: AlertTriangle,
};

const tones = {
  info: "text-ink border-line",
  success: "text-success border-success/30",
  error: "text-danger border-danger/35",
};

export function Toasts() {
  const toasts = useUiStore((state) => state.toasts);
  const dismiss = useUiStore((state) => state.dismissToast);

  if (toasts.length === 0) return null;

  return (
    <div className="pointer-events-none fixed bottom-5 right-5 z-[60] flex w-[340px] flex-col gap-2">
      {toasts.map((toast) => {
        const Icon = icons[toast.tone];
        return (
          <div
            key={toast.id}
            className={`glass pointer-events-auto flex items-start gap-2.5 rounded-2xl border px-3.5 py-3 animate-in ${tones[toast.tone]}`}
          >
            <Icon size={15} className="mt-0.5 shrink-0" />
            <p className="min-w-0 flex-1 text-xs leading-relaxed">{toast.text}</p>
            <button
              type="button"
              className="shrink-0 text-faint transition hover:text-ink"
              onClick={() => dismiss(toast.id)}
              aria-label="Закрыть уведомление"
            >
              <X size={13} />
            </button>
          </div>
        );
      })}
    </div>
  );
}
