import { useEffect, useMemo, useState } from "react";
import {
  Brain,
  Check,
  Database,
  FileText,
  History,
  Loader2,
  Pencil,
  Plus,
  RefreshCw,
  Search,
  Trash2,
} from "lucide-react";
import { api } from "../lib/api";
import { formatDateTime } from "../lib/format";
import type { Fact, ProfilePayload, WikiFact } from "../lib/types";
import {
  Button,
  EmptyState,
  Field,
  Modal,
  Select,
  Spinner,
  TextArea,
  TextInput,
} from "../components/ui";

type SubTab = "facts" | "sources" | "wiki" | "timeline";

const SUBTABS: { id: SubTab; label: string; icon: typeof Brain }[] = [
  { id: "facts", label: "Факты", icon: Database },
  { id: "sources", label: "Источники", icon: Brain },
  { id: "wiki", label: "Вики", icon: FileText },
  { id: "timeline", label: "Таймлайн", icon: History },
];

const SCOPES = [
  { value: "", label: "Все источники" },
  { value: "postgres", label: "PostgreSQL memory_facts" },
  { value: "legacy_user", label: "JSON · пользователь" },
  { value: "legacy_lucy", label: "JSON · Lyci" },
];

const FACT_SCOPES = [
  { value: "postgres", label: "PostgreSQL" },
  { value: "legacy_user", label: "JSON · пользователь" },
  { value: "legacy_lucy", label: "JSON · Lyci" },
];

export function MemorySettings() {
  const [tab, setTab] = useState<SubTab>("facts");

  return (
    <div>
      <div className="mb-5 flex items-start gap-3">
        <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border border-strong bg-accentSoft">
          <Brain size={17} className="text-accent" />
        </div>
        <div>
          <h3 className="text-base font-semibold tracking-tight text-ink">Память</h3>
          <p className="mt-0.5 text-xs leading-relaxed text-faint">
            Реальные источники: PostgreSQL pgvector, JSON-факты, wiki и таймлайн. Без второй
            параллельной памяти.
          </p>
        </div>
      </div>

      <div className="mb-4 flex flex-wrap gap-1 rounded-xl border border-line p-1">
        {SUBTABS.map((item) => (
          <button
            key={item.id}
            type="button"
            onClick={() => setTab(item.id)}
            className={`flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs transition ${
              tab === item.id ? "bg-accentSoft text-ink" : "text-faint hover:text-ink"
            }`}
          >
            <item.icon size={13} />
            {item.label}
          </button>
        ))}
      </div>

      {tab === "facts" && <FactsTab />}
      {tab === "sources" && <SourcesTab />}
      {tab === "wiki" && <WikiTab />}
      {tab === "timeline" && <TimelineTab />}
    </div>
  );
}

function FactsTab() {
  const [facts, setFacts] = useState<Fact[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [query, setQuery] = useState("");
  const [scope, setScope] = useState("postgres");
  const [subject, setSubject] = useState("");
  const [categories, setCategories] = useState<{ subject: string; count: number }[]>([]);
  const [semantic, setSemantic] = useState(false);
  const [editing, setEditing] = useState<Fact | null>(null);
  const [creating, setCreating] = useState(false);
  const [deleteId, setDeleteId] = useState<string | null>(null);

  const load = async () => {
    setLoading(true);
    setError("");
    try {
      if (semantic && query.trim() && scope !== "legacy_user" && scope !== "legacy_lucy") {
        const result = await api.searchFacts(query.trim());
        setFacts(result.items);
        setTotal(result.items.length);
      } else if (scope === "") {
        const results = await Promise.all([
          api.facts({ query, subject, scope: "postgres" }).catch(() => ({ items: [], total: 0 })),
          api.facts({ query, scope: "legacy_user" }).catch(() => ({ items: [], total: 0 })),
          api.facts({ query, scope: "legacy_lucy" }).catch(() => ({ items: [], total: 0 })),
        ]);
        const withSource = results.flatMap((result) => result.items);
        setFacts(withSource);
        setTotal(withSource.length);
      } else {
        const result = await api.facts({ query, subject, scope });
        setFacts(result.items);
        setTotal(result.total);
      }
    } catch (cause) {
      setError((cause as Error).message);
      setFacts([]);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [scope, semantic]);

  useEffect(() => {
    api.categories().then((result) => setCategories(result.items)).catch(() => undefined);
  }, []);

  const remove = async (fact: Fact) => {
    try {
      if (fact.scope === "postgres") {
        await api.deleteFact(Number(fact.id));
      } else {
        await api.deleteLegacyFact(fact.scope === "legacy_lucy" ? "lucy" : "user", Number(fact.index));
      }
      setDeleteId(null);
      await load();
    } catch (cause) {
      setError((cause as Error).message);
    }
  };

  return (
    <div>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <div className="relative min-w-[200px] flex-1">
          <Search size={14} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-faint" />
          <TextInput
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter") load();
            }}
            placeholder="Поиск по фактам"
            className="pl-9"
          />
        </div>
        <Select value={scope} onChange={(event) => setScope(event.target.value)} className="w-auto">
          {SCOPES.map((item) => (
            <option key={item.value} value={item.value}>
              {item.label}
            </option>
          ))}
        </Select>
        <Select
          value={subject}
          onChange={(event) => setSubject(event.target.value)}
          className="w-auto"
        >
          <option value="">Все темы</option>
          {categories.map((category) => (
            <option key={category.subject} value={category.subject}>
              {category.subject} ({category.count})
            </option>
          ))}
        </Select>
        <Button variant="subtle" size="sm" className="h-10" onClick={load}>
          <RefreshCw size={13} /> Обновить
        </Button>
        <Button
          variant={semantic ? "primary" : "outline"}
          size="sm"
          className="h-10"
          onClick={() => setSemantic(!semantic)}
          title="Семантический поиск по pgvector"
        >
          <Brain size={13} /> Смысл
        </Button>
        <Button variant="primary" size="sm" className="h-10" onClick={() => setCreating(true)}>
          <Plus size={13} /> Факт
        </Button>
      </div>

      <div className="mb-2 flex items-center justify-between text-[11px] text-faint">
        <span>
          {loading ? "Читаю…" : `Показано ${facts.length} из ${total}`}
          {semantic && " · семантический режим"}
        </span>
        {error && <span className="text-danger">{error}</span>}
      </div>

      {loading ? (
        <div className="flex items-center justify-center gap-2 py-10 text-xs text-dim">
          <Spinner /> Загружаю факты…
        </div>
      ) : facts.length === 0 ? (
        <div className="rounded-2xl border border-line">
          <EmptyState
            icon={<Database size={20} />}
            title="Фактов не найдено"
            hint={error || "Измени фильтр или добавь факт вручную — он сразу попадёт в память."}
          />
        </div>
      ) : (
        <div className="space-y-2">
          {facts.map((fact) => {
            const key = `${fact.scope}-${fact.id}`;
            return (
              <div key={key} className="rounded-xl border border-line bg-raised/30 p-3">
                <div className="flex items-start gap-2">
                  <p className="min-w-0 flex-1 text-sm leading-relaxed text-ink">{fact.fact}</p>
                  <div className="flex shrink-0 gap-1">
                    <button
                      type="button"
                      className="icon-btn h-7 w-7"
                      onClick={() => setEditing(fact)}
                      title="Изменить"
                    >
                      <Pencil size={12} />
                    </button>
                    <button
                      type="button"
                      className={`icon-btn h-7 w-7 ${deleteId === key ? "text-danger" : ""}`}
                      onClick={() => (deleteId === key ? remove(fact) : setDeleteId(key))}
                      title={deleteId === key ? "Подтвердить удаление" : "Удалить"}
                    >
                      {deleteId === key ? <Check size={12} /> : <Trash2 size={12} />}
                    </button>
                  </div>
                </div>
                <div className="mt-1.5 flex flex-wrap items-center gap-2 text-[10px] text-faint">
                  <span className="chip px-1.5 py-0 text-[9px]">{fact.scope}</span>
                  <span className="chip px-1.5 py-0 text-[9px]">{fact.subject}</span>
                  <span className="chip px-1.5 py-0 text-[9px]">
                    уверенность {Math.round(Number(fact.confidence) * 100)}%
                  </span>
                  <span>· {fact.times_seen}×</span>
                  {fact.similarity !== undefined && <span>· сходство {fact.similarity}</span>}
                  {fact.last_seen_at && <span>· {formatDateTime(fact.last_seen_at)}</span>}
                </div>
              </div>
            );
          })}
        </div>
      )}

      <FactEditor
        open={creating || Boolean(editing)}
        fact={editing}
        onClose={() => {
          setCreating(false);
          setEditing(null);
        }}
        onSaved={async () => {
          setCreating(false);
          setEditing(null);
          await load();
        }}
      />
    </div>
  );
}

function FactEditor({
  open,
  fact,
  onClose,
  onSaved,
}: {
  open: boolean;
  fact: Fact | null;
  onClose: () => void;
  onSaved: () => Promise<void>;
}) {
  const [scope, setScope] = useState("postgres");
  const [text, setText] = useState("");
  const [subject, setSubject] = useState("user");
  const [confidence, setConfidence] = useState(0.8);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!open) return;
    if (fact) {
      setScope(fact.scope);
      setText(fact.fact);
      setSubject(fact.subject || "user");
      setConfidence(Number(fact.confidence) || 0.8);
    } else {
      setScope("postgres");
      setText("");
      setSubject("user");
      setConfidence(0.8);
    }
    setError("");
  }, [open, fact]);

  const save = async () => {
    if (!text.trim()) {
      setError("Факт не может быть пустым");
      return;
    }
    setSaving(true);
    try {
      if (fact) {
        if (fact.scope === "postgres" && scope === "postgres") {
          await api.updateFact(Number(fact.id), {
            fact: text.trim(),
            subject,
            confidence,
          });
        } else {
          await api.updateLegacyFact(
            fact.scope === "legacy_lucy" ? "lucy" : "user",
            Number(fact.index),
            text.trim(),
          );
        }
      } else if (scope === "postgres") {
        await api.addFact({ fact: text.trim(), subject, confidence });
      } else {
        await api.addLegacyFact(scope === "legacy_lucy" ? "lucy" : "user", text.trim());
      }
      await onSaved();
    } catch (cause) {
      setError((cause as Error).message);
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal open={open} onClose={onClose} title={fact ? "Изменить факт" : "Новый факт"} width="min(560px, 94vw)">
      <div className="space-y-4 p-6">
        <Field label="Источник" hint={fact ? "Источник существующего факта не меняется." : undefined}>
          <Select value={scope} onChange={(event) => setScope(event.target.value)} disabled={Boolean(fact)}>
            {FACT_SCOPES.map((item) => (
              <option key={item.value} value={item.value}>
                {item.label}
              </option>
            ))}
          </Select>
        </Field>
        <Field label="Факт">
          <TextArea
            rows={4}
            value={text}
            onChange={(event) => setText(event.target.value)}
            placeholder="Что Lyci должна помнить"
            autoFocus
          />
        </Field>
        {scope === "postgres" && (
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Тема">
              <TextInput value={subject} onChange={(event) => setSubject(event.target.value)} />
            </Field>
            <Field label="Уверенность">
              <TextInput
                type="number"
                min={0}
                max={1}
                step={0.05}
                value={confidence}
                onChange={(event) => setConfidence(Number(event.target.value))}
              />
            </Field>
          </div>
        )}
        {error && <p className="text-xs text-danger">{error}</p>}
        <div className="flex justify-end gap-2 border-t border-line pt-4">
          <Button variant="ghost" onClick={onClose}>
            Отмена
          </Button>
          <Button variant="primary" onClick={save} disabled={saving}>
            {saving ? <Loader2 size={13} className="spin-slow" /> : <Check size={13} />} Сохранить
          </Button>
        </div>
      </div>
    </Modal>
  );
}

function SourcesTab() {
  const [sources, setSources] = useState<Record<string, unknown> | null>(null);
  const [profile, setProfile] = useState<ProfilePayload | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    api.sources().then(setSources).catch((cause) => setError((cause as Error).message));
    api.profile().then(setProfile).catch(() => undefined);
  }, []);

  const memorySystem = (sources?.memory_system || {}) as Record<string, unknown>;
  const postgres = (sources?.postgres || []) as { source: string; count: number }[];
  const legacy = (sources?.legacy || []) as { source: string; count: number }[];

  return (
    <div className="space-y-3">
      {error && <p className="text-xs text-danger">{error}</p>}

      <div className="grid gap-3 sm:grid-cols-3">
        <StatCard label="Факты в PostgreSQL" value={profile?.counts.facts ?? "—"} hint="memory_facts" />
        <StatCard label="Эпизоды" value={profile?.counts.episodes ?? "—"} hint="episodes" />
        <StatCard label="Цели" value={profile?.counts.goals ?? "—"} hint="goals, не done" />
      </div>

      <div className="rounded-2xl border border-line p-4">
        <p className="section-title mb-2">Источники PostgreSQL</p>
        {postgres.length === 0 ? (
          <p className="text-xs text-faint">Нет данных или PostgreSQL недоступен.</p>
        ) : (
          <div className="space-y-1">
            {postgres.map((item) => (
              <div key={item.source} className="flex items-center gap-2 text-xs">
                <span className="font-mono text-dim">{item.source}</span>
                <span className="ml-auto font-mono text-faint">{item.count}</span>
              </div>
            ))}
          </div>
        )}
      </div>

      <div className="rounded-2xl border border-line p-4">
        <p className="section-title mb-2">JSON-факты</p>
        <div className="space-y-1">
          {legacy.map((item) => (
            <div key={item.source} className="flex items-center gap-2 text-xs">
              <span className="font-mono text-dim">{item.source}</span>
              <span className="ml-auto font-mono text-faint">{item.count}</span>
            </div>
          ))}
        </div>
      </div>

      <div className="rounded-2xl border border-line p-4">
        <p className="section-title mb-2">memory_system</p>
        {Object.keys(memorySystem).length === 0 ? (
          <p className="text-xs text-faint">Модуль не отдал статистику.</p>
        ) : (
          <div className="grid gap-2 sm:grid-cols-2">
            {Object.entries(memorySystem).map(([key, value]) => (
              <div key={key} className="rounded-lg border border-line bg-raised/30 px-2.5 py-1.5">
                <p className="text-[10px] uppercase tracking-wider text-faint">{key}</p>
                <p className="truncate font-mono text-[11px] text-dim">
                  {typeof value === "object" ? JSON.stringify(value) : String(value)}
                </p>
              </div>
            ))}
          </div>
        )}
        {profile?.user && (
          <p className="mt-3 text-[11px] text-faint">
            Профиль: {profile.user.name || "без имени"} · {profile.user.locale} · автономия L
            {profile.user.autonomy_level} · создан {formatDateTime(profile.user.created_at)}
          </p>
        )}
      </div>
    </div>
  );
}

function StatCard({ label, value, hint }: { label: string; value: number | string; hint: string }) {
  return (
    <div className="rounded-2xl border border-line bg-raised/30 p-4">
      <p className="text-[10px] uppercase tracking-wider text-faint">{label}</p>
      <p className="mt-1 text-2xl font-semibold text-ink">{value}</p>
      <p className="font-mono text-[10px] text-faint">{hint}</p>
    </div>
  );
}

function WikiTab() {
  const [items, setItems] = useState<WikiFact[]>([]);
  const [query, setQuery] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const load = async (value: string) => {
    setLoading(true);
    try {
      const result = await api.wiki(value);
      setItems(result.items);
      setError("");
    } catch (cause) {
      setError((cause as Error).message);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    load("");
  }, []);

  const visible = useMemo(() => items.slice(0, 200), [items]);

  return (
    <div>
      <div className="mb-3 flex gap-2">
        <TextInput
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter") load(query);
          }}
          placeholder="Поиск по wiki"
        />
        <Button variant="subtle" size="sm" className="h-10 shrink-0" onClick={() => load(query)}>
          <Search size={13} /> Найти
        </Button>
      </div>
      {loading ? (
        <div className="flex justify-center py-10">
          <Spinner />
        </div>
      ) : error ? (
        <p className="text-xs text-danger">{error}</p>
      ) : visible.length === 0 ? (
        <EmptyState icon={<FileText size={20} />} title="Wiki пуста" hint="Стабильные факты появятся после диалогов." />
      ) : (
        <div className="space-y-2">
          {visible.map((item, index) => {
            const record = item as Record<string, unknown>;
            return (
              <div key={String(record.id || index)} className="rounded-xl border border-line bg-raised/30 px-3 py-2">
                <p className="text-sm text-ink">{String(record.text || record.fact || "")}</p>
                <p className="mt-1 flex flex-wrap gap-2 font-mono text-[10px] text-faint">
                  <span>{String(record.source || "—")}</span>
                  <span>· уверенность {String(record.confidence ?? "—")}</span>
                  <span>· {String(record.id || "")}</span>
                </p>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

function TimelineTab() {
  const [items, setItems] = useState<Record<string, unknown>[]>([]);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    api
      .timeline(60)
      .then((result) => setItems(result.items))
      .catch(() => undefined)
      .finally(() => setLoading(false));
  }, []);

  if (loading) {
    return (
      <div className="flex justify-center py-10">
        <Spinner />
      </div>
    );
  }

  if (items.length === 0) {
    return <EmptyState icon={<History size={20} />} title="Таймлайн пуст" hint="Записи появляются после диалогов." />;
  }

  return (
    <div className="relative space-y-3 pl-4">
      <span className="absolute bottom-2 left-1 top-2 w-px bg-line" aria-hidden />
      {[...items].reverse().map((entry, index) => (
        <div key={index} className="relative rounded-xl border border-line bg-raised/30 p-3">
          <span className="absolute -left-4 top-4 h-2 w-2 rounded-full bg-accent" aria-hidden />
          <p className="mb-1 font-mono text-[10px] text-faint">
            {formatDateTime(String(entry.timestamp || ""))}
          </p>
          <p className="whitespace-pre-wrap text-[12px] leading-relaxed text-dim">
            <span className="text-faint">Вы: </span>
            {String(entry.user || "—")}
          </p>
          <p className="mt-1 whitespace-pre-wrap text-[12px] leading-relaxed text-ink">
            <span className="text-faint">Lyci: </span>
            {String(entry.assistant || "—")}
          </p>
        </div>
      ))}
    </div>
  );
}
