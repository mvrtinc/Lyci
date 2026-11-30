import { Check, ShieldQuestion, X } from "lucide-react";
import { useEffect, useState } from "react";
import { api } from "../lib/api";
import { useUiStore } from "../store/ui";
import { Button, Modal } from "./ui";

export function ConfirmDialog() {
  const confirm = useUiStore((state) => state.confirm);
  const setConfirm = useUiStore((state) => state.setConfirm);
  const dismissConfirm = useUiStore((state) => state.dismissConfirm);
  const toast = useUiStore((state) => state.toast);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!confirm?.expires_at) return;
    const timeout = window.setTimeout(() => dismissConfirm(confirm.id),
      Math.max(0, confirm.expires_at * 1000 - Date.now()));
    return () => window.clearTimeout(timeout);
  }, [confirm, dismissConfirm]);

  const resolve = async (approved: boolean) => {
    if (!confirm) return;
    setBusy(true);
    try {
      await api.confirm(confirm.id, approved);
      dismissConfirm(confirm.id);
    } catch (error) {
      toast((error as Error).message, "error");
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      open={Boolean(confirm)}
      onClose={() => setConfirm(null)}
      title="Подтверждение действия"
      subtitle="Backend ждёт решения — без ответа действие не выполнится"
      width="min(600px, 94vw)"
    >
      <div className="space-y-4 p-6">
        <div className="flex items-start gap-3">
          <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border border-warn/40 bg-warn/10">
            <ShieldQuestion size={18} className="text-warn" />
          </div>
          <div className="min-w-0">
            <p className="text-sm font-medium text-ink">{confirm?.action}</p>
            <p className="mt-1 break-all font-mono text-[11px] text-faint">{confirm?.target}</p>
          </div>
        </div>

        {confirm?.preview && (
          <pre className="max-h-64 overflow-auto whitespace-pre-wrap rounded-xl border border-line bg-bg-deep/50 p-3 font-mono text-[11px] leading-relaxed text-dim">
            {confirm.preview}
          </pre>
        )}

        <div className="flex justify-end gap-2 border-t border-line pt-4">
          <Button variant="ghost" onClick={() => resolve(false)} disabled={busy}>
            <X size={14} /> Отклонить
          </Button>
          <Button variant="primary" onClick={() => resolve(true)} disabled={busy}>
            <Check size={14} /> Подтвердить
          </Button>
        </div>
      </div>
    </Modal>
  );
}
