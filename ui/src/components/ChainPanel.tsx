import {
  AlertTriangle,
  BellRing,
  Check,
  Clock3,
  Loader2,
  MessageSquare,
  Mic,
  Search,
  ShieldQuestion,
  Wrench,
} from "lucide-react";
import { motion } from "framer-motion";
import { formatClock } from "../lib/format";
import { useChatStore } from "../store/chat";
import { EmptyState, StatusDot } from "./ui";

function StepIcon({ kind, status }: { kind: string; status: string }) {
  if (status === "running") return <Loader2 size={13} className="spin-slow text-accent" />;
  if (status === "error") return <AlertTriangle size={13} className="text-danger" />;
  if (kind.startsWith("tool:")) return <Wrench size={13} className="text-dim" />;
  if (kind === "search") return <Search size={13} className="text-dim" />;
  if (kind === "proactive") return <BellRing size={13} className="text-dim" />;
  if (kind === "realtime") return <Mic size={13} className="text-dim" />;
  if (kind === "turn") return <MessageSquare size={13} className="text-dim" />;
  if (kind.startsWith("hitl")) return <ShieldQuestion size={13} className="text-warn" />;
  if (kind === "automation") return <Clock3 size={13} className="text-dim" />;
  if (status === "ok") return <Check size={13} className="text-success" />;
  return <StatusDot tone="dim" />;
}

const statusTone = (status: string) =>
  status === "running" ? "text-accent" : status === "error" ? "text-danger" : "text-faint";

export function ChainPanel() {
  const chain = useChatStore((state) => state.chain);
  const statusText = useChatStore((state) => state.statusText);
  const voiceState = useChatStore((state) => state.voiceState);
  const busy = useChatStore((state) => state.busy);

  return (
    <motion.aside
      className="glass hidden h-full w-[330px] shrink-0 flex-col overflow-hidden rounded-none border-y-0 border-r-0 xl:flex"
      initial={{ opacity: 0, x: 12 }}
      animate={{ opacity: 1, x: 0 }}
      exit={{ opacity: 0, x: 12 }}
      transition={{ duration: 0.18 }}
    >
      <div className="border-b border-line px-4 py-3">
        <div className="flex items-center justify-between">
          <h2 className="section-title">Цепочка действий</h2>
          <span className="flex items-center gap-1.5 text-[10px] text-dim">
            <StatusDot tone={busy ? "warn" : "success"} pulse={busy} />
            {busy ? "выполняется" : "ожидание"}
          </span>
        </div>
        <p className="mt-1 truncate text-[11px] text-faint">
          {statusText} · голос: {voiceLabel(voiceState)}
        </p>
      </div>

      <div className="min-h-0 flex-1 overflow-auto px-3 py-3">
        {chain.length === 0 ? (
          <EmptyState
            icon={<Wrench size={20} />}
            title="История действий пока пуста"
            hint="Здесь появятся действия и результаты Lyci."
          />
        ) : (
          <ol className="relative space-y-1.5 pl-5">
            <span className="absolute bottom-2 left-[7px] top-2 w-px bg-line" aria-hidden />
            {chain.map((step) => (
              <li key={step.id} className="relative rounded-xl border border-transparent px-2 py-1.5 hover:border-line hover:bg-raised/40">
                <span className="absolute -left-5 top-2 flex h-3.5 w-3.5 items-center justify-center rounded-full bg-panel">
                  <StepIcon kind={step.kind} status={step.status} />
                </span>
                <div className="flex items-baseline justify-between gap-2">
                  <p className={`min-w-0 flex-1 truncate text-[12px] ${step.status === "error" ? "text-danger" : "text-ink"}`}>
                    {step.title}
                  </p>
                  <span className="shrink-0 font-mono text-[9px] text-faint">{formatClock(step.ts)}</span>
                </div>
                {step.detail && (
                  <p className={`mt-0.5 line-clamp-3 break-words font-mono text-[10px] leading-snug ${statusTone(step.status)}`}>
                    {step.detail}
                  </p>
                )}
              </li>
            ))}
          </ol>
        )}
      </div>

    </motion.aside>
  );
}

function voiceLabel(state: string): string {
  if (state === "speaking") return "говорит";
  if (state === "listening") return "слушает";
  if (state === "thinking") return "думает";
  return "тишина";
}
