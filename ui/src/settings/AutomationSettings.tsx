import { useEffect, useState } from "react";
import {
  Activity,
  AlertTriangle,
  CalendarClock,
  Check,
  Loader2,
  RefreshCw,
  ShieldCheck,
  ShieldQuestion,
  Workflow,
  X,
  Zap,
} from "lucide-react";
import { api } from "../lib/api";
import { formatDateTime, relativeTime } from "../lib/format";
import type { ActionLogItem, AutomationJob, AutonomyPayload, HitlItem } from "../lib/types";
import { Button, EmptyState, Field, Slider, Spinner } from "../components/ui";
import { ActionHistory, actionStateLabel } from "../components/ActionHistory";

const LEVELS = [
  { level: 0, label: "L0 · только предложения", hint: "Любое действие требует подтверждения." },
  { level: 1, label: "L1 · безопасные действия", hint: "Рискованные операции по-прежнему через HITL." },
  { level: 2, label: "L2 · обычная работа", hint: "Рутинные действия без лишних вопросов." },
  { level: 3, label: "L3 · расширенная автономия", hint: "Больше шагов выполняется самостоятельно." },
  { level: 4, label: "L4 · максимальная", hint: "Риск-список HITL всё равно остаётся в силе." },
];

const TRIGGERS = [
  { id: "morning_check", label: "Утренняя проверка" },
  { id: "weekly_digest", label: "Недельный дайджест" },
  { id: "staleness_scan", label: "Скан устаревших целей" },
];

export function AutomationSettings({
  notify,
}: {
  notify: (text: string, tone?: "info" | "success" | "error") => void;
}) {
  const [autonomy, setAutonomy] = useState<AutonomyPayload | null>(null);
  const [level, setLevel] = useState(1);
  const [budget, setBudget] = useState(6);
  const [saving, setSaving] = useState(false);
  const [autonomyError, setAutonomyError] = useState("");

  const [jobs, setJobs] = useState<AutomationJob[]>([]);
  const [jobsLoading, setJobsLoading] = useState(true);
  const [hitl, setHitl] = useState<HitlItem[]>([]);
  const [actions, setActions] = useState<ActionLogItem[]>([]);
  const [actionsLoading, setActionsLoading] = useState(true);
  const [firing, setFiring] = useState("");
  const [resolving, setResolving] = useState<number | null>(null);

  const loadAutonomy = async () => {
    setAutonomyError("");
    try {
      const result = await api.autonomy();
      setAutonomy(result);
      setLevel(result.level);
      setBudget(result.daily_budget);
    } catch (error) {
      setAutonomy(null);
      setAutonomyError((error as Error).message);
    }
  };

  const loadJobs = async () => {
    setJobsLoading(true);
    try {
      const result = await api.jobs();
      setJobs(result.items);
    } catch {
      setJobs([]);
    } finally {
      setJobsLoading(false);
    }
  };

  const loadHitl = async () => {
    try {
      const result = await api.hitl("pending");
      setHitl(result.items);
    } catch {
      setHitl([]);
    }
  };

  const loadActions = async () => {
    setActionsLoading(true);
    try {
      const result = await api.actions(40, 0);
      setActions(result.items);
    } catch {
      setActions([]);
    } finally {
      setActionsLoading(false);
    }
  };

  useEffect(() => {
    loadAutonomy();
    loadJobs();
    loadHitl();
    loadActions();
    const refresh = () => { void loadJobs(); void loadHitl(); void loadActions(); };
    window.addEventListener("lyci:automation", refresh);
    return () => window.removeEventListener("lyci:automation", refresh);
  }, []);

  const saveAutonomy = async () => {
    setSaving(true);
    try {
      const result = await api.setAutonomy(level, budget);
      setAutonomy(result);
      notify("Автономия обновлена", "success");
    } catch (error) {
      notify((error as Error).message, "error");
    } finally {
      setSaving(false);
    }
  };

  const fire = async (trigger: string) => {
    setFiring(trigger);
    try {
      await api.fire(trigger);
      notify("Триггер запущен", "success");
      window.setTimeout(loadJobs, 1200);
    } catch (error) {
      notify((error as Error).message, "error");
    } finally {
      setFiring("");
    }
  };

  const resolve = async (item: HitlItem, approved: boolean) => {
    setResolving(item.id);
    try {
      const result = await api.resolveHitl(item.id, approved);
      if (result.ok === false) {
        notify(String(result.error || "Подтверждение уже неактуально"), "error");
      } else {
        notify(approved ? "Действие подтверждено" : "Действие отклонено", "success");
      }
      await loadHitl();
      await loadActions();
    } catch (error) {
      notify((error as Error).message, "error");
    } finally {
      setResolving(null);
    }
  };

  return (
    <div>
      <div className="mb-5 flex items-start gap-3">
        <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border border-strong bg-accentSoft">
          <Workflow size={17} className="text-accent" />
        </div>
        <div>
          <h3 className="text-base font-semibold tracking-tight text-ink">Автоматизация</h3>
          <p className="mt-0.5 text-xs leading-relaxed text-faint">
            OODA-цикл, планировщик APScheduler и HITL-заявки. Уровень автономии можно менять здесь.
          </p>
        </div>
      </div>

      <section className="rounded-2xl border border-line p-4">
        <div className="mb-3 flex items-center justify-between">
          <p className="section-title">Автономия</p>
          <button type="button" className="icon-btn h-7 w-7" onClick={loadAutonomy} title="Обновить">
            <RefreshCw size={12} />
          </button>
        </div>

        {autonomyError ? (
          <p className="text-xs leading-relaxed text-danger">{autonomyError}</p>
        ) : !autonomy ? (
          <div className="flex justify-center py-6">
            <Spinner />
          </div>
        ) : (
          <>
            <Field label="Уровень" hint={LEVELS[level]?.hint}>
              <Slider
                min={0}
                max={4}
                value={level}
                onChange={setLevel}
                format={() => LEVELS[level]?.label.split(" · ")[0] || `L${level}`}
              />
            </Field>
            <div className="mt-1 flex justify-between px-0.5 text-[10px] text-faint">
              {LEVELS.map((item) => (
                <button
                  key={item.level}
                  type="button"
                  onClick={() => setLevel(item.level)}
                  className={`rounded px-1 transition ${level === item.level ? "text-accent" : "hover:text-ink"}`}
                >
                  L{item.level}
                </button>
              ))}
            </div>
            <p className="mt-2 text-sm text-ink">{LEVELS[level]?.label}</p>

            <Field label="Дневной бюджет проактивных действий" className="mt-4">
              <Slider
                min={0}
                max={50}
                value={budget}
                onChange={setBudget}
                format={(value) => `${value}/день`}
              />
            </Field>

            <div className="mt-4 flex flex-wrap gap-1.5">
              <span className="chip text-[10px]">устаревание: {autonomy.staleness_days} дн</span>
              {autonomy.risk_action_types.map((action) => (
                <span key={action} className="chip px-2 py-0.5 text-[10px] text-warn">
                  <ShieldCheck size={9} /> {action}
                </span>
              ))}
            </div>

            <div className="mt-4 flex items-center gap-3">
              <Button variant="primary" size="sm" onClick={saveAutonomy} disabled={saving}>
                {saving ? <Loader2 size={13} className="spin-slow" /> : <Check size={13} />}
                Применить
              </Button>
              <span className="text-[11px] text-faint">Сохраняется в settings.yaml и users.autonomy_level</span>
            </div>
          </>
        )}
      </section>

      <section className="mt-4 rounded-2xl border border-line p-4">
        <div className="mb-3 flex items-center justify-between">
          <p className="section-title">Планировщик</p>
          <button type="button" className="icon-btn h-7 w-7" onClick={loadJobs} title="Обновить">
            <RefreshCw size={12} />
          </button>
        </div>

        {jobsLoading ? (
          <div className="flex justify-center py-4">
            <Spinner />
          </div>
        ) : jobs.length === 0 ? (
          <p className="text-xs text-faint">Задания недоступны — проактивный движок не поднялся.</p>
        ) : (
          <div className="space-y-1.5">
            {jobs.map((job) => (
              <div key={job.id} className="flex items-center gap-2 rounded-lg border border-line bg-raised/30 px-2.5 py-1.5">
                <CalendarClock size={12} className="shrink-0 text-dim" />
                <span className="min-w-0 flex-1 truncate text-xs text-ink">{job.name}</span>
                <span className="shrink-0 text-[10px] text-faint">
                  {job.next_run ? relativeTime(job.next_run) : "—"}
                </span>
              </div>
            ))}
          </div>
        )}

        <div className="mt-3 flex flex-wrap gap-2">
          {TRIGGERS.map((trigger) => (
            <Button
              key={trigger.id}
              variant="subtle"
              size="sm"
              onClick={() => fire(trigger.id)}
              disabled={Boolean(firing)}
            >
              {firing === trigger.id ? <Loader2 size={12} className="spin-slow" /> : <Zap size={12} />}
              {trigger.label}
            </Button>
          ))}
        </div>
      </section>

      <section className="mt-4 rounded-2xl border border-line p-4">
        <div className="mb-3 flex items-center justify-between">
          <p className="section-title">HITL-заявки</p>
          <button type="button" className="icon-btn h-7 w-7" onClick={loadHitl} title="Обновить">
            <RefreshCw size={12} />
          </button>
        </div>

        {hitl.length === 0 ? (
          <p className="flex items-center gap-2 text-xs text-faint">
            <ShieldCheck size={12} className="text-success" /> Ожидающих подтверждений нет.
          </p>
        ) : (
          <div className="space-y-2">
            {hitl.map((item) => (
              <div key={item.id} className="rounded-xl border border-warn/30 bg-warn/5 p-3">
                <div className="flex items-start gap-2">
                  <ShieldQuestion size={14} className="mt-0.5 shrink-0 text-warn" />
                  <div className="min-w-0 flex-1">
                    <p className="font-mono text-xs text-ink">{item.action_type}</p>
                    <p className="mt-0.5 text-[11px] text-dim">{item.reason}</p>
                    <p className="mt-1 truncate font-mono text-[10px] text-faint">
                      {JSON.stringify(item.params)}
                    </p>
                  </div>
                  <span className="shrink-0 text-[10px] text-faint">{formatDateTime(item.created_at)}</span>
                </div>
                {item.action_id && <ActionHistory id={item.action_id} />}
                <div className="mt-2 flex gap-2">
                  <Button
                    variant="primary"
                    size="sm"
                    onClick={() => resolve(item, true)}
                    disabled={resolving === item.id}
                  >
                    {resolving === item.id ? <Loader2 size={12} className="spin-slow" /> : <Check size={12} />}
                    Подтвердить
                  </Button>
                  <Button
                    variant="ghost"
                    size="sm"
                    className="text-danger"
                    onClick={() => resolve(item, false)}
                    disabled={resolving === item.id}
                  >
                    <X size={12} /> Отклонить
                  </Button>
                </div>
              </div>
            ))}
          </div>
        )}
      </section>

      <section className="mt-4 rounded-2xl border border-line p-4">
        <div className="mb-3 flex items-center justify-between">
          <p className="section-title">Журнал действий</p>
          <button type="button" className="icon-btn h-7 w-7" onClick={loadActions} title="Обновить">
            <RefreshCw size={12} />
          </button>
        </div>

        {actionsLoading ? (
          <div className="flex justify-center py-4">
            <Spinner />
          </div>
        ) : actions.length === 0 ? (
          <EmptyState
            icon={<Activity size={18} />}
            title="Журнал пуст"
            hint="Здесь появится история действий и подтверждений."
          />
        ) : (
          <div className="max-h-72 space-y-1 overflow-auto">
            {actions.map((item) => (
              <div key={item.id} className="rounded-lg px-2 py-1.5 text-[11px] hover:bg-soft/40">
                <div className="flex items-center gap-2">
                <span
                  className={
                    (item.execution_state || item.status) === "completed" || (!item.execution_state && item.status === "succeeded")
                      ? "text-success"
                      : ["failed", "rejected", "expired"].includes(item.execution_state || item.status)
                        ? "text-danger"
                        : "text-warn"
                  }
                >
                  {(item.execution_state || item.status) === "completed" || (!item.execution_state && item.status === "succeeded") ? <Check size={11} /> : <AlertTriangle size={11} />}
                </span>
                <span className="min-w-0 flex-1 truncate font-mono text-dim">{item.action_type}</span>
                {item.is_proactive && <span className="chip px-1.5 py-0 text-[9px]">proactive</span>}
                <span className="shrink-0 text-[10px] text-faint">{relativeTime(item.created_at)}</span>
                </div>
                {item.execution_state && <p className={item.execution_state === "unknown" ? "text-warn" : "text-dim"}>{actionStateLabel(item.execution_state)}</p>}
                {item.action_id && <ActionHistory id={item.action_id} />}
              </div>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
