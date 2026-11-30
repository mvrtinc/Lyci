import { useEffect, useMemo, useState } from "react";
import { Check, Pencil, Plus, ShieldAlert, Trash2, Wand2, Wrench, X } from "lucide-react";
import { api } from "../lib/api";
import { useUiStore } from "../store/ui";
import type { Scenario, ScenarioActionData, ToolInfo } from "../lib/types";
import { TopBar } from "../components/TopBar";
import { Button, EmptyState, Field, Modal, Select, Spinner, TextArea, TextInput, Toggle } from "../components/ui";

const ACTION_TYPES: { value: string; label: string }[] = [
  { value: "open_url", label: "Открыть сайт" },
  { value: "launch_app", label: "Запустить приложение" },
  { value: "open_path", label: "Открыть путь" },
  { value: "move_path", label: "Переместить" },
  { value: "copy_path", label: "Скопировать" },
  { value: "delete_path", label: "Удалить" },
  { value: "say", label: "Сказать" },
];

const emptyScenario = (): Scenario => ({
  id: "",
  name: "",
  enabled: true,
  triggers: [],
  memory: "",
  actions: [{ type: "say", text: "" }],
});

export function SkillsView() {
  const toast = useUiStore((state) => state.toast);
  const [scenarios, setScenarios] = useState<Scenario[]>([]);
  const [tools, setTools] = useState<ToolInfo[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [editing, setEditing] = useState<Scenario | null>(null);
  const [deleting, setDeleting] = useState<Scenario | null>(null);
  const [saving, setSaving] = useState(false);

  const load = async () => {
    setLoading(true);
    setError("");
    try {
      const [scenarioResult, toolResult] = await Promise.all([api.scenarios(), api.tools()]);
      setScenarios(scenarioResult.items);
      setTools(toolResult.items);
    } catch (cause) {
      setError((cause as Error).message);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    load();
  }, []);

  const save = async () => {
    if (!editing) return;
    if (!editing.name.trim()) {
      toast("Укажи название навыка", "error");
      return;
    }
    if (editing.triggers.length === 0) {
      toast("Добавь хотя бы одну фразу-триггер", "error");
      return;
    }
    setSaving(true);
    try {
      await api.saveScenario({
        ...editing,
        name: editing.name.trim(),
        triggers: editing.triggers.map((item) => item.trim()).filter(Boolean),
        actions: editing.actions.filter((action) => action.type),
      });
      toast("Навык сохранён", "success");
      setEditing(null);
      await load();
    } catch (cause) {
      toast((cause as Error).message, "error");
    } finally {
      setSaving(false);
    }
  };

  const toggleEnabled = async (scenario: Scenario) => {
    try {
      await api.saveScenario({ ...scenario, enabled: !scenario.enabled });
      setScenarios((items) =>
        items.map((item) =>
          item.id === scenario.id ? { ...item, enabled: !item.enabled } : item,
        ),
      );
    } catch (cause) {
      toast((cause as Error).message, "error");
    }
  };

  const remove = async () => {
    if (!deleting) return;
    try {
      await api.deleteScenario(deleting.id);
      toast("Навык удалён", "success");
      setDeleting(null);
      await load();
    } catch (cause) {
      toast((cause as Error).message, "error");
    }
  };

  const risky = useMemo(() => tools.filter((tool) => tool.risk).length, [tools]);

  return (
    <div className="flex h-full min-h-0 flex-col">
      <TopBar
        title="Skills"
        subtitle="Сценарии с триггерами и реальный реестр инструментов OODA"
        actions={
          <Button variant="primary" size="sm" onClick={() => setEditing(emptyScenario())}>
            <Plus size={14} /> Новый навык
          </Button>
        }
      />

      <div className="min-h-0 flex-1 overflow-auto">
        <div className="mx-auto max-w-5xl space-y-6 px-5 py-6">
          {loading ? (
            <div className="flex items-center justify-center gap-3 py-16 text-sm text-dim">
              <Spinner /> Загружаю навыки и инструменты…
            </div>
          ) : error ? (
            <EmptyState icon={<Wand2 size={22} />} title="Не удалось загрузить Skills" hint={error} />
          ) : (
            <>
              <section>
                <div className="mb-3 flex items-end justify-between">
                  <div>
                    <h2 className="text-sm font-semibold text-ink">Навыки-сценарии</h2>
                    <p className="text-xs text-faint">
                      Хранятся в <span className="font-mono">scenarios.json</span>. Это исполняемые
                      действия, а не документы RAG-памяти.
                    </p>
                  </div>
                  <span className="chip">{scenarios.length} всего</span>
                </div>

                {scenarios.length === 0 ? (
                  <div className="card">
                    <EmptyState
                      icon={<Wand2 size={22} />}
                      title="Навыков пока нет"
                      hint="Создай первый навык: фраза-триггер + действия. Он начнёт работать сразу после сохранения."
                      action={
                        <Button variant="primary" size="sm" onClick={() => setEditing(emptyScenario())}>
                          <Plus size={14} /> Создать
                        </Button>
                      }
                    />
                  </div>
                ) : (
                  <div className="grid gap-3 lg:grid-cols-2">
                    {scenarios.map((scenario) => (
                      <article key={scenario.id} className="card hoverable p-4">
                        <div className="flex items-start gap-3">
                          <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl border border-line bg-raised/60">
                            <Wand2 size={15} className="text-accent" />
                          </div>
                          <div className="min-w-0 flex-1">
                            <div className="flex items-center gap-2">
                              <h3 className="truncate text-sm font-medium text-ink">{scenario.name}</h3>
                              <span className={`chip px-2 py-0 text-[10px] ${scenario.enabled ? "text-success" : "text-faint"}`}>
                                {scenario.enabled ? "включён" : "выключен"}
                              </span>
                            </div>
                            <p className="mt-1 line-clamp-2 text-[11px] text-faint">
                              Триггеры: {scenario.triggers.join(", ") || "—"}
                            </p>
                          </div>
                          <Toggle checked={scenario.enabled} onChange={() => toggleEnabled(scenario)} />
                        </div>

                        {scenario.memory && (
                          <p className="mt-3 line-clamp-2 rounded-lg border border-line bg-bg-deep/40 px-2.5 py-1.5 text-[11px] text-dim">
                            {scenario.memory}
                          </p>
                        )}

                        <div className="mt-3 flex flex-wrap gap-1.5">
                          {scenario.actions.slice(0, 4).map((action, index) => (
                            <span key={`${action.type}-${index}`} className="chip px-2 py-0.5 text-[10px]">
                              {ACTION_TYPES.find((item) => item.value === action.type)?.label || action.type}
                            </span>
                          ))}
                          {scenario.actions.length > 4 && (
                            <span className="chip px-2 py-0.5 text-[10px]">+{scenario.actions.length - 4}</span>
                          )}
                        </div>

                        <div className="mt-3 flex items-center gap-2">
                          <Button variant="subtle" size="sm" onClick={() => setEditing(scenario)}>
                            <Pencil size={12} /> Изменить
                          </Button>
                          <Button
                            variant="ghost"
                            size="sm"
                            className="text-danger"
                            onClick={() => setDeleting(scenario)}
                          >
                            <Trash2 size={12} /> Удалить
                          </Button>
                        </div>
                      </article>
                    ))}
                  </div>
                )}
              </section>

              <section>
                <div className="mb-3 flex items-end justify-between">
                  <div>
                    <h2 className="text-sm font-semibold text-ink">Инструменты OODA</h2>
                    <p className="text-xs text-faint">
                      Реестр, доступный проактивному движку. Рискованные действия проходят через HITL.
                    </p>
                  </div>
                  <div className="flex gap-2">
                    <span className="chip">{tools.length} инструментов</span>
                    {risky > 0 && (
                      <span className="chip text-warn">
                        <ShieldAlert size={11} /> {risky} рискованных
                      </span>
                    )}
                  </div>
                </div>

                {tools.length === 0 ? (
                  <div className="card">
                    <EmptyState
                      icon={<Wrench size={22} />}
                      title="Реестр инструментов недоступен"
                      hint="Проверь PostgreSQL и проактивный движок — без него инструменты OODA не регистрируются."
                    />
                  </div>
                ) : (
                  <div className="grid gap-2 md:grid-cols-2">
                    {tools.map((tool) => (
                      <div key={tool.name} className="card flex items-start gap-3 p-3">
                        <div className="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-line bg-raised/50">
                          <Wrench size={13} className="text-dim" />
                        </div>
                        <div className="min-w-0">
                          <div className="flex items-center gap-2">
                            <p className="font-mono text-xs text-ink">{tool.name}</p>
                            {tool.risk && (
                              <span className="chip px-1.5 py-0 text-[9px] text-warn">
                                <ShieldAlert size={9} /> HITL
                              </span>
                            )}
                          </div>
                          <p className="mt-0.5 line-clamp-2 text-[11px] leading-snug text-faint">
                            {tool.description}
                          </p>
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </section>
            </>
          )}
        </div>
      </div>

      <ScenarioEditor
        scenario={editing}
        saving={saving}
        onChange={setEditing}
        onClose={() => setEditing(null)}
        onSave={save}
      />

      <Modal
        open={Boolean(deleting)}
        onClose={() => setDeleting(null)}
        title="Удалить навык?"
        subtitle={deleting?.name}
        width="min(460px, 92vw)"
      >
        <div className="space-y-4 p-6">
          <p className="text-sm text-dim">
            Сценарий будет удалён из <span className="font-mono">scenarios.json</span>. Отменить это
            действие нельзя.
          </p>
          <div className="flex justify-end gap-2">
            <Button variant="ghost" onClick={() => setDeleting(null)}>
              Отмена
            </Button>
            <Button variant="danger" onClick={remove}>
              <Trash2 size={14} /> Удалить
            </Button>
          </div>
        </div>
      </Modal>
    </div>
  );
}

function ScenarioEditor({
  scenario,
  saving,
  onChange,
  onClose,
  onSave,
}: {
  scenario: Scenario | null;
  saving: boolean;
  onChange: (scenario: Scenario | null) => void;
  onClose: () => void;
  onSave: () => void;
}) {
  if (!scenario) return null;
  const patch = (changes: Partial<Scenario>) => onChange({ ...scenario, ...changes });
  const patchAction = (index: number, changes: Partial<ScenarioActionData>) => {
    const actions = scenario.actions.map((action, position) =>
      position === index ? { ...action, ...changes } : action,
    );
    patch({ actions });
  };

  return (
    <Modal
      open={Boolean(scenario)}
      onClose={onClose}
      title={scenario.id ? "Изменить навык" : "Новый навык"}
      subtitle="Триггеры сравниваются с репликой без пунктуации"
      width="min(760px, 94vw)"
    >
      <div className="space-y-4 p-6">
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Название">
            <TextInput
              value={scenario.name}
              onChange={(event) => patch({ name: event.target.value })}
              placeholder="Например: Утренний отчёт"
            />
          </Field>
          <Field label="Состояние">
            <div className="flex h-10 items-center rounded-xl border border-line px-3">
              <Toggle
                checked={scenario.enabled}
                onChange={(enabled) => patch({ enabled })}
                label={scenario.enabled ? "Включён" : "Выключен"}
              />
            </div>
          </Field>
        </div>

        <Field
          label="Триггеры"
          hint="Каждая строка — отдельная фраза. Регистр и пунктуация не важны."
        >
          <TextArea
            rows={3}
            value={scenario.triggers.join("\n")}
            onChange={(event) => patch({ triggers: event.target.value.split("\n") })}
            placeholder={"доброе утро\nчто по погоде"}
          />
        </Field>

        <Field label="Память сценария" hint="Текст добавляется в контекст, когда навык сработал.">
          <TextArea
            rows={2}
            value={scenario.memory}
            onChange={(event) => patch({ memory: event.target.value })}
            placeholder="Например: пользователь предпочитает краткие ответы"
          />
        </Field>

        <div>
          <div className="mb-2 flex items-center justify-between">
            <span className="label mb-0">Действия</span>
            <Button
              variant="subtle"
              size="sm"
              onClick={() => patch({ actions: [...scenario.actions, { type: "say", text: "" }] })}
            >
              <Plus size={13} /> Добавить
            </Button>
          </div>

          <div className="space-y-2">
            {scenario.actions.map((action, index) => (
              <div key={index} className="rounded-xl border border-line bg-raised/30 p-3">
                <div className="flex items-center gap-2">
                  <Select
                    value={action.type}
                    onChange={(event) => patchAction(index, { type: event.target.value })}
                    className="max-w-[220px]"
                  >
                    {ACTION_TYPES.map((type) => (
                      <option key={type.value} value={type.value}>
                        {type.label}
                      </option>
                    ))}
                  </Select>
                  <button
                    type="button"
                    className="icon-btn ml-auto"
                    onClick={() => patch({ actions: scenario.actions.filter((_, position) => position !== index) })}
                    title="Убрать действие"
                  >
                    <X size={14} />
                  </button>
                </div>

                <div className="mt-2 grid gap-2 sm:grid-cols-2">
                  {action.type === "open_url" && (
                    <Field label="URL" className="sm:col-span-2">
                      <TextInput
                        value={action.url || ""}
                        onChange={(event) => patchAction(index, { url: event.target.value })}
                        placeholder="https://example.com"
                      />
                    </Field>
                  )}
                  {action.type === "launch_app" && (
                    <Field label="Приложение" className="sm:col-span-2">
                      <TextInput
                        value={action.target || ""}
                        onChange={(event) => patchAction(index, { target: event.target.value })}
                        placeholder="notepad"
                      />
                    </Field>
                  )}
                  {["open_path", "delete_path"].includes(action.type) && (
                    <Field label="Путь" className="sm:col-span-2">
                      <TextInput
                        value={action.path || ""}
                        onChange={(event) => patchAction(index, { path: event.target.value })}
                        placeholder="C:\\Users\\..."
                      />
                    </Field>
                  )}
                  {["move_path", "copy_path"].includes(action.type) && (
                    <>
                      <Field label="Откуда">
                        <TextInput
                          value={action.source || ""}
                          onChange={(event) => patchAction(index, { source: event.target.value })}
                        />
                      </Field>
                      <Field label="Куда">
                        <TextInput
                          value={action.destination || ""}
                          onChange={(event) => patchAction(index, { destination: event.target.value })}
                        />
                      </Field>
                    </>
                  )}
                  {action.type === "say" && (
                    <Field label="Фраза" className="sm:col-span-2">
                      <TextInput
                        value={action.text || ""}
                        onChange={(event) => patchAction(index, { text: event.target.value })}
                        placeholder="Что сказать"
                      />
                    </Field>
                  )}
                </div>
              </div>
            ))}
          </div>
        </div>

        <div className="flex justify-end gap-2 border-t border-line pt-4">
          <Button variant="ghost" onClick={onClose}>
            Отмена
          </Button>
          <Button variant="primary" onClick={onSave} disabled={saving}>
            <Check size={14} /> {saving ? "Сохраняю…" : "Сохранить"}
          </Button>
        </div>
      </div>
    </Modal>
  );
}
