import { useEffect, useMemo, useState } from "react";
import {
  Brain,
  Check,
  Cpu,
  Globe,
  Loader2,
  Mic,
  Palette,
  Save,
  Search,
  ShieldCheck,
  SlidersHorizontal,
  Sparkles,
  Workflow,
  Zap,
} from "lucide-react";
import { api, ApiError } from "../lib/api";
import type {
  GeneralData,
  ModelSettingsData,
  SearchData,
  SearchResult,
  SettingsPayload,
  VoiceData,
} from "../lib/types";
import { THEMES } from "../lib/themes";
import { useUiStore } from "../store/ui";
import type { SettingsTab } from "../store/ui";
import { AutomationSettings } from "../settings/AutomationSettings";
import { MemorySettings } from "../settings/MemorySettings";
import {
  Button,
  Field,
  Modal,
  Select,
  Slider,
  Spinner,
  TextArea,
  TextInput,
  Toggle,
} from "./ui";

const TABS: { id: SettingsTab; label: string; icon: typeof Palette }[] = [
  { id: "appearance", label: "Оформление", icon: Palette },
  { id: "memory", label: "Память", icon: Brain },
  { id: "general", label: "Общие", icon: SlidersHorizontal },
  { id: "model", label: "Модель", icon: Cpu },
  { id: "voice", label: "Голос", icon: Mic },
  { id: "search", label: "Веб-поиск", icon: Globe },
  { id: "automation", label: "Автоматизация", icon: Workflow },
];

export function SettingsModal() {
  const open = useUiStore((state) => state.settingsOpen);
  const tab = useUiStore((state) => state.settingsTab);
  const close = useUiStore((state) => state.closeSettings);
  const setTab = useUiStore((state) => state.setSettingsTab);
  const toast = useUiStore((state) => state.toast);

  const [settings, setSettings] = useState<SettingsPayload | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  const load = async (silent = false) => {
    if (!silent) setLoading(true);
    setError("");
    try {
      const payload = await api.settings();
      setSettings(payload);
    } catch (cause) {
      setError(cause instanceof ApiError ? cause.message : (cause as Error).message);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (open) load();
  }, [open]);

  useEffect(() => {
    const handler = () => {
      if (useUiStore.getState().settingsOpen) load(true);
    };
    window.addEventListener("lyci:settings", handler);
    return () => window.removeEventListener("lyci:settings", handler);
  }, []);

  const updated = (next: SettingsPayload) => setSettings(next);

  return (
    <Modal
      open={open}
      onClose={close}
      title="Настройки"
      subtitle="Изменения сохраняются автоматически"
      width="min(1080px, 95vw)"
    >
      <div className="flex min-h-[520px]">
        <nav className="w-[210px] shrink-0 border-r border-line bg-raised/20 p-3">
          {TABS.map((item) => (
            <button
              key={item.id}
              type="button"
              onClick={() => setTab(item.id)}
              className={`mb-0.5 flex w-full items-center gap-2.5 rounded-xl border px-3 py-2 text-left text-[13px] transition ${
                tab === item.id
                  ? "border-strong bg-accentSoft text-ink"
                  : "border-transparent text-dim hover:bg-soft/50 hover:text-ink"
              }`}
            >
              <item.icon size={15} className={tab === item.id ? "text-accent" : ""} />
              {item.label}
            </button>
          ))}

          <div className="mt-4 rounded-xl border border-line bg-bg-deep/30 p-2.5 text-[10px] leading-relaxed text-faint">
            <span className="flex items-center gap-1.5 text-dim">
              <ShieldCheck size={11} className="text-success" /> Секреты не покидают backend
            </span>
            <p className="mt-1">Ключи API не возвращаются в UI — только признак «ключ задан».</p>
          </div>
        </nav>

        <div className="min-h-0 min-w-0 flex-1 overflow-auto p-6">
          {loading && !settings ? (
            <div className="flex h-full items-center justify-center gap-3 text-sm text-dim">
              <Spinner /> Читаю настройки backend…
            </div>
          ) : error && !settings ? (
            <div className="flex h-full flex-col items-center justify-center gap-3 text-center">
              <p className="text-sm text-danger">{error}</p>
              <Button variant="subtle" size="sm" onClick={() => load()}>
                Повторить
              </Button>
            </div>
          ) : settings ? (
            <>
              {tab === "appearance" && <AppearanceSection />}
              {tab === "memory" && <MemorySettings />}
              {tab === "general" && (
                <GeneralSection settings={settings} onUpdated={updated} notify={toast} />
              )}
              {tab === "model" && (
                <ModelSection settings={settings} onUpdated={updated} notify={toast} />
              )}
              {tab === "voice" && (
                <VoiceSection settings={settings} onUpdated={updated} notify={toast} />
              )}
              {tab === "search" && (
                <SearchSection settings={settings} onUpdated={updated} notify={toast} />
              )}
              {tab === "automation" && <AutomationSettings notify={toast} />}
            </>
          ) : null}
        </div>
      </div>
    </Modal>
  );
}

function SectionHeader({
  title,
  subtitle,
  icon: Icon,
}: {
  title: string;
  subtitle: string;
  icon: typeof Palette;
}) {
  return (
    <div className="mb-5 flex items-start gap-3">
      <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border border-strong bg-accentSoft">
        <Icon size={17} className="text-accent" />
      </div>
      <div>
        <h3 className="text-base font-semibold tracking-tight text-ink">{title}</h3>
        <p className="mt-0.5 text-xs leading-relaxed text-faint">{subtitle}</p>
      </div>
    </div>
  );
}

function SaveRow({
  saving,
  onSave,
  dirty,
  note,
}: {
  saving: boolean;
  onSave: () => void;
  dirty: boolean;
  note?: string;
}) {
  return (
    <div className="mt-6 flex flex-wrap items-center gap-3 border-t border-line pt-4">
      <Button variant="primary" size="sm" onClick={onSave} disabled={saving || !dirty}>
        {saving ? <Loader2 size={13} className="spin-slow" /> : <Save size={13} />}
        {saving ? "Сохраняю…" : "Сохранить"}
      </Button>
      <span className="text-[11px] text-faint">
        {note || (dirty ? "Есть несохранённые изменения" : "Изменений нет")}
      </span>
    </div>
  );
}

/* --------------------------------------------------------------- Оформление */

function AppearanceSection() {
  const theme = useUiStore((state) => state.theme);
  const setTheme = useUiStore((state) => state.setTheme);
  const compact = useUiStore((state) => state.compact);
  const setCompact = useUiStore((state) => state.setCompact);
  const motion = useUiStore((state) => state.motion);
  const setMotion = useUiStore((state) => state.setMotion);

  return (
    <div>
      <SectionHeader
        title="Оформление"
        subtitle="Тема меняет всё приложение и сохраняется на этом устройстве."
        icon={Palette}
      />

      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
        {THEMES.map((item) => {
          const active = item.id === theme;
          return (
            <button
              key={item.id}
              type="button"
              onClick={() => setTheme(item.id)}
              className={`relative overflow-hidden rounded-2xl border p-3 text-left transition ${
                active ? "border-strong shadow-glow" : "border-line hover:border-strong"
              }`}
              style={{ background: item.swatches[0] }}
            >
              <div className="mb-3 flex h-14 items-end gap-1.5 rounded-xl p-2" style={{ background: item.swatches[1] }}>
                <span className="h-7 w-7 rounded-lg" style={{ background: item.swatches[2] }} />
                <span className="h-4 flex-1 rounded-md opacity-70" style={{ background: item.swatches[3] }} />
                <span className="h-2 w-6 rounded-full opacity-50" style={{ background: item.swatches[3] }} />
              </div>
              <div className="flex items-center gap-2">
                <p className="text-sm font-medium" style={{ color: item.swatches[3] }}>
                  {item.name}
                </p>
                {active && (
                  <span className="ml-auto flex h-5 w-5 items-center justify-center rounded-full" style={{ background: item.swatches[2], color: item.swatches[0] }}>
                    <Check size={12} />
                  </span>
                )}
              </div>
              <p className="mt-1 text-[11px] leading-snug opacity-70" style={{ color: item.swatches[3] }}>
                {item.hint}
              </p>
            </button>
          );
        })}
      </div>

      <div className="mt-6 space-y-4 rounded-2xl border border-line p-4">
        <Toggle
          checked={compact}
          onChange={setCompact}
          label="Компактный режим"
          hint="Меньше вертикальных отступов в чате и списках."
        />
        <Toggle
          checked={motion}
          onChange={setMotion}
          label="Анимации интерфейса"
          hint="Плавные появления и переходы. Выключи, если важна максимальная производительность."
        />
      </div>
    </div>
  );
}

/* -------------------------------------------------------------------- Общие */

function GeneralSection({
  settings,
  onUpdated,
  notify,
}: {
  settings: SettingsPayload;
  onUpdated: (settings: SettingsPayload) => void;
  notify: (text: string, tone?: "info" | "success" | "error") => void;
}) {
  const [draft, setDraft] = useState<GeneralData>(settings.general);
  const [saving, setSaving] = useState(false);

  useEffect(() => setDraft(settings.general), [settings.general]);
  const dirty = JSON.stringify(draft) !== JSON.stringify(settings.general);
  const patch = (changes: Partial<GeneralData>) => setDraft({ ...draft, ...changes });

  const save = async () => {
    setSaving(true);
    try {
      const result = await api.saveGeneral(draft as unknown as Record<string, unknown>);
      onUpdated({ ...settings, general: result });
      notify("Общие настройки сохранены", "success");
    } catch (error) {
      notify((error as Error).message, "error");
      // Realtime мог не подняться — backend вернул флаг обратно.
      try {
        onUpdated(await api.settings());
      } catch {
        /* ignore */
      }
    } finally {
      setSaving(false);
    }
  };

  return (
    <div>
      <SectionHeader
        title="Общие"
        subtitle="Доступ к инструментам, сценариям и realtime-режиму."
        icon={SlidersHorizontal}
      />

      <div className="space-y-4">
        <div className="rounded-2xl border border-line p-4">
          <p className="section-title mb-3">Инструменты</p>
          <div className="space-y-4">
            <Toggle
              checked={draft.file_tools_enabled}
              onChange={(value) => patch({ file_tools_enabled: value })}
              label="Файловые операции"
              hint="Чтение и запись файлов в project_root. Опасные действия подтверждаются в UI."
            />
            <Toggle
              checked={draft.system_tools_enabled}
              onChange={(value) => patch({ system_tools_enabled: value })}
              label="Системные инструменты"
              hint="Открытие сайтов, запуск приложений, работа с папками Windows."
            />
            <Toggle
              checked={draft.scenarios_enabled}
              onChange={(value) => patch({ scenarios_enabled: value })}
              label="Сценарии (Skills)"
              hint="Триггеры и действия из вкладки Skills. Отключение не удаляет сценарии."
            />
          </div>
        </div>

        <div className="rounded-2xl border border-line p-4">
          <p className="section-title mb-3">Realtime</p>
          <div className="space-y-4">
            <Toggle
              checked={draft.realtime_enabled}
              onChange={(value) => patch({ realtime_enabled: value })}
              label="Realtime-режим"
              hint="Постоянное слушание микрофона, barge-in и события реального времени. Запускается сразу."
            />
            <Toggle
              checked={draft.realtime_vision_enabled}
              onChange={(value) => patch({ realtime_vision_enabled: value })}
              label="Зрение рабочего стола"
              hint="Снимки экрана для контекста; работают только вместе с realtime."
              disabled={!draft.realtime_enabled}
            />
            <Toggle
              checked={draft.realtime_ocr_enabled}
              onChange={(value) => patch({ realtime_ocr_enabled: value })}
              label="OCR"
              hint="Распознавание текста на снимках экрана."
              disabled={!draft.realtime_enabled}
            />
            <Toggle
              checked={draft.realtime_vlm_enabled}
              onChange={(value) => patch({ realtime_vlm_enabled: value })}
              label="VLM-описание кадра"
              hint="Отправка кадра vision-провайдеру для описания."
              disabled={!draft.realtime_enabled}
            />
            <Field label="Аудиоустройство" hint="Пусто — устройство по умолчанию.">
              <TextInput
                value={draft.realtime_audio_device}
                onChange={(event) => patch({ realtime_audio_device: event.target.value })}
                placeholder="Название или индекс устройства"
              />
            </Field>
          </div>
        </div>
      </div>

      <SaveRow
        saving={saving}
        dirty={dirty}
        onSave={save}
        note={draft.realtime_enabled ? "Realtime запустится сразу после сохранения" : undefined}
      />
    </div>
  );
}

/* ------------------------------------------------------------------- Модель */

function ModelSection({
  settings,
  onUpdated,
  notify,
}: {
  settings: SettingsPayload;
  onUpdated: (settings: SettingsPayload) => void;
  notify: (text: string, tone?: "info" | "success" | "error") => void;
}) {
  const [draft, setDraft] = useState<ModelSettingsData>(settings.model);
  const [key, setKey] = useState("");
  const [saving, setSaving] = useState(false);
  const [models, setModels] = useState<string[]>([]);
  const [modelsSource, setModelsSource] = useState("");
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState("");

  useEffect(() => setDraft(settings.model), [settings.model]);
  const dirty = JSON.stringify({ ...draft }) !== JSON.stringify(settings.model) || Boolean(key);
  const patch = (changes: Partial<ModelSettingsData>) => setDraft({ ...draft, ...changes });

  const catalogModels = settings.catalog.models[draft.llm_provider] || [];
  const options = useMemo(() => {
    const combined = new Set([...catalogModels, ...models]);
    return Array.from(combined).filter(Boolean);
  }, [catalogModels, models]);

  const fetchModels = async () => {
    try {
      const result = await api.models();
      setModels(result.models);
      setModelsSource(result.source + (result.error ? ` · ${result.error}` : ""));
      notify(`Модели: ${result.models.length} (${result.source})`, "info");
    } catch (error) {
      notify((error as Error).message, "error");
    }
  };

  const test = async () => {
    setTesting(true);
    setTestResult("");
    try {
      const result = await api.testModel();
      if (result.ok) {
        setTestResult(`Связь есть · ${result.latency_ms} мс · моделей: ${result.models}`);
      } else {
        setTestResult(`Ошибка: ${result.error}`);
      }
    } catch (error) {
      setTestResult((error as Error).message);
    } finally {
      setTesting(false);
    }
  };

  const save = async () => {
    setSaving(true);
    try {
      const body: Record<string, unknown> = {
        llm_provider: draft.llm_provider,
        model: draft.model,
        qwen_base_url: draft.qwen_base_url,
        opencode_cli_path: draft.opencode_cli_path,
        temperature: draft.temperature,
        max_tokens: draft.max_tokens,
        timeout: draft.timeout,
        verify_ssl: draft.verify_ssl,
        fallback_enabled: draft.fallback_enabled,
        llama_autostart: draft.llama_autostart,
        llama_server_dir: draft.llama_server_dir,
        llama_model_path: draft.llama_model_path,
        llama_port: draft.llama_port,
        system_prompt: draft.system_prompt,
      };
      if (key.trim()) body.qwen_api_key = key.trim();
      const result = await api.saveModel(body);
      onUpdated({ ...settings, model: result });
      setKey("");
      notify("Настройки модели сохранены", "success");
    } catch (error) {
      notify((error as Error).message, "error");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div>
      <SectionHeader
        title="Модель"
        subtitle="Провайдер, параметры генерации и локальный резерв llama.cpp."
        icon={Cpu}
      />

      <div className="grid gap-4 lg:grid-cols-2">
        <Field label="Провайдер">
          <Select
            value={draft.llm_provider}
            onChange={(event) => patch({ llm_provider: event.target.value, model: "" })}
          >
            {Object.entries(settings.catalog.providers).map(([label, value]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </Select>
        </Field>

        <Field label="Модель" hint={modelsSource || "Список можно обновить из провайдера"}>
          <div className="flex gap-2">
            <TextInput
              list="lyci-models"
              value={draft.model}
              onChange={(event) => patch({ model: event.target.value })}
              placeholder="Название модели"
            />
            <datalist id="lyci-models">
              {options.map((model) => (
                <option key={model} value={model} />
              ))}
            </datalist>
            <Button variant="subtle" size="sm" className="h-10 shrink-0" onClick={fetchModels}>
              <Zap size={13} /> Список
            </Button>
          </div>
        </Field>

        <Field
          label="API-ключ"
          hint={draft.qwen_api_key_set ? "Ключ уже сохранён. Пустое поле не меняет его." : "Ключ ещё не задан."}
        >
          <TextInput
            type="password"
            value={key}
            onChange={(event) => setKey(event.target.value)}
            placeholder={draft.qwen_api_key_set ? "•••••••• (сохранён)" : "Вставь ключ"}
            autoComplete="new-password"
          />
        </Field>

        <Field label="Base URL" hint="Для OpenAI-совместимых провайдеров и локального llama-server.">
          <TextInput
            value={draft.qwen_base_url}
            onChange={(event) => patch({ qwen_base_url: event.target.value })}
            placeholder="https://..."
          />
        </Field>

        <Field label="OpenCode CLI" hint="Путь к исполняемому файлу для режима opencode_cli.">
          <TextInput
            value={draft.opencode_cli_path}
            onChange={(event) => patch({ opencode_cli_path: event.target.value })}
            placeholder="opencode"
          />
        </Field>

        <Field label="Таймаут, секунд">
          <TextInput
            type="number"
            min={5}
            max={300}
            value={draft.timeout}
            onChange={(event) => patch({ timeout: Number(event.target.value) })}
          />
        </Field>
      </div>

      <div className="mt-4 grid gap-4 lg:grid-cols-2">
        <Field label="Температура">
          <Slider
            min={0}
            max={2}
            step={0.05}
            value={draft.temperature}
            onChange={(value) => patch({ temperature: value })}
            format={(value) => value.toFixed(2)}
          />
        </Field>
        <Field label="Max tokens">
          <TextInput
            type="number"
            min={64}
            max={32768}
            value={draft.max_tokens}
            onChange={(event) => patch({ max_tokens: Number(event.target.value) })}
          />
        </Field>
      </div>

      <div className="mt-4 space-y-4 rounded-2xl border border-line p-4">
        <Toggle
          checked={draft.verify_ssl}
          onChange={(value) => patch({ verify_ssl: value })}
          label="Проверять SSL"
          hint="Отключение полезно только для локального самоподписанного сервера."
        />
        <Toggle
          checked={draft.fallback_enabled}
          onChange={(value) => patch({ fallback_enabled: value })}
          label="Запасной провайдер"
          hint="При ошибке основного провайдера Lyci переключится на резервный путь."
        />
      </div>

      <div className="mt-4 space-y-4 rounded-2xl border border-line p-4">
        <p className="section-title">Локальный llama.cpp</p>
        <Toggle
          checked={draft.llama_autostart}
          onChange={(value) => patch({ llama_autostart: value })}
          label="Поднимать локальный резерв"
          hint="Запускается в фоне даже при облачной основной модели."
        />
        <div className="grid gap-3 md:grid-cols-3">
          <Field label="Папка llama-server" className="md:col-span-2">
            <TextInput
              value={draft.llama_server_dir}
              onChange={(event) => patch({ llama_server_dir: event.target.value })}
              placeholder="C:\\llama"
            />
          </Field>
          <Field label="Порт">
            <TextInput
              type="number"
              min={1}
              max={65535}
              value={draft.llama_port}
              onChange={(event) => patch({ llama_port: Number(event.target.value) })}
            />
          </Field>
        </div>
        <Field label="Путь к GGUF-модели" hint="Пусто — первый *.gguf из папки models.">
          <TextInput
            value={draft.llama_model_path}
            onChange={(event) => patch({ llama_model_path: event.target.value })}
            placeholder="C:\\llama\\models\\model.gguf"
          />
        </Field>
      </div>

      <Field label="Системный промпт" className="mt-4" hint="Персона и правила Lyci. Применяется к новым запросам.">
        <TextArea
          rows={5}
          value={draft.system_prompt}
          onChange={(event) => patch({ system_prompt: event.target.value })}
        />
      </Field>

      <div className="mt-4 flex flex-wrap items-center gap-2">
        <Button variant="subtle" size="sm" onClick={test} disabled={testing}>
          {testing ? <Loader2 size={13} className="spin-slow" /> : <ShieldCheck size={13} />}
          Проверить связь
        </Button>
        {testResult && <span className="text-[11px] text-dim">{testResult}</span>}
      </div>

      <SaveRow saving={saving} dirty={dirty} onSave={save} />
    </div>
  );
}

/* -------------------------------------------------------------------- Голос */

function VoiceSection({
  settings,
  onUpdated,
  notify,
}: {
  settings: SettingsPayload;
  onUpdated: (settings: SettingsPayload) => void;
  notify: (text: string, tone?: "info" | "success" | "error") => void;
}) {
  const [draft, setDraft] = useState<VoiceData>(settings.voice);
  const [saving, setSaving] = useState(false);
  const [testText, setTestText] = useState("Привет! Это тест голоса Lyci.");
  const [testing, setTesting] = useState(false);

  useEffect(() => setDraft(settings.voice), [settings.voice]);
  const dirty = JSON.stringify(draft) !== JSON.stringify(settings.voice);
  const patch = (changes: Partial<VoiceData>) => setDraft({ ...draft, ...changes });

  const save = async () => {
    setSaving(true);
    try {
      const result = await api.saveVoice(draft as unknown as Record<string, unknown>);
      onUpdated({ ...settings, voice: result });
      notify("Голосовые настройки сохранены", "success");
    } catch (error) {
      notify((error as Error).message, "error");
    } finally {
      setSaving(false);
    }
  };

  const test = async () => {
    setTesting(true);
    try {
      await api.testVoice(testText);
      notify("Озвучка запущена", "info");
    } catch (error) {
      notify((error as Error).message, "error");
    } finally {
      setTesting(false);
    }
  };

  return (
    <div>
      <SectionHeader
        title="Голос"
        subtitle="Синтез речи и параметры распознавания. Изменения применяются сразу."
        icon={Mic}
      />

      <div className="space-y-4 rounded-2xl border border-line p-4">
        <Toggle
          checked={draft.tts_enabled}
          onChange={(value) => patch({ tts_enabled: value })}
          label="Озвучивать ответы"
          hint="Когда выключено, Lyci отвечает только текстом."
        />
        <div className="grid gap-4 md:grid-cols-2">
          <Field label="Движок TTS">
            <Select
              value={draft.tts_engine}
              onChange={(event) => patch({ tts_engine: event.target.value })}
            >
              {Object.entries(settings.catalog.tts_engines).map(([label, value]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </Select>
          </Field>
          <Field label="Громкость">
            <Slider
              min={0}
              max={1.5}
              step={0.05}
              value={draft.tts_volume}
              onChange={(value) => patch({ tts_volume: value })}
              format={(value) => `${Math.round(value * 100)}%`}
            />
          </Field>
        </div>
      </div>

      {draft.tts_engine === "edge" && (
        <div className="mt-4 grid gap-4 rounded-2xl border border-line p-4 md:grid-cols-2">
          <Field label="Голос Edge TTS">
            <Select
              value={draft.edge_tts_voice}
              onChange={(event) => patch({ edge_tts_voice: event.target.value })}
            >
              {Object.entries(settings.catalog.tts_voices).map(([label, value]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </Select>
          </Field>
          <Field label="Темп" hint="Например: +0%, +10%, -5%">
            <TextInput
              value={draft.edge_tts_rate}
              onChange={(event) => patch({ edge_tts_rate: event.target.value })}
            />
          </Field>
        </div>
      )}

      {draft.tts_engine === "silero" && (
        <div className="mt-4 grid gap-4 rounded-2xl border border-line p-4 md:grid-cols-2">
          <Field label="Спикер Silero">
            <Select
              value={draft.silero_speaker}
              onChange={(event) => patch({ silero_speaker: event.target.value })}
            >
              {Object.entries(settings.catalog.silero_speakers).map(([label, value]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </Select>
          </Field>
          <Field label="Скорость">
            <Slider
              min={0.5}
              max={2}
              step={0.05}
              value={draft.tts_silero_speed}
              onChange={(value) => patch({ tts_silero_speed: value })}
              format={(value) => `${value.toFixed(2)}x`}
            />
          </Field>
        </div>
      )}

      {draft.tts_engine === "xtts" && (
        <Field
          label="Референсный голос XTTS"
          className="mt-4 rounded-2xl border border-line p-4"
          hint="WAV-файл с образцом голоса."
        >
          <TextInput
            value={draft.xtts_reference_wav}
            onChange={(event) => patch({ xtts_reference_wav: event.target.value })}
            placeholder="C:\\...\\reference.wav"
          />
        </Field>
      )}

      <div className="mt-4 rounded-2xl border border-line p-4">
        <p className="section-title mb-3">Распознавание речи</p>
        <div className="grid gap-4 md:grid-cols-3">
          <Field label="Язык STT">
            <TextInput
              value={draft.stt_language}
              onChange={(event) => patch({ stt_language: event.target.value })}
              placeholder="ru-RU"
            />
          </Field>
          <Field label="Таймаут прослушивания, с">
            <TextInput
              type="number"
              min={2}
              max={60}
              value={draft.stt_listen_timeout}
              onChange={(event) => patch({ stt_listen_timeout: Number(event.target.value) })}
            />
          </Field>
          <Field label="Лимит фразы, с">
            <TextInput
              type="number"
              min={5}
              max={120}
              value={draft.stt_phrase_limit}
              onChange={(event) => patch({ stt_phrase_limit: Number(event.target.value) })}
            />
          </Field>
        </div>
      </div>

      <div className="mt-4 flex flex-wrap items-end gap-2 rounded-2xl border border-line p-4">
        <Field label="Проверка голоса" className="min-w-[240px] flex-1">
          <TextInput value={testText} onChange={(event) => setTestText(event.target.value)} />
        </Field>
        <Button variant="subtle" size="sm" className="h-10" onClick={test} disabled={testing}>
          {testing ? <Loader2 size={13} className="spin-slow" /> : <Mic size={13} />}
          Озвучить
        </Button>
        <Button variant="ghost" size="sm" className="h-10" onClick={() => api.stopSpeech()}>
          Стоп
        </Button>
      </div>

      <SaveRow saving={saving} dirty={dirty} onSave={save} />
    </div>
  );
}

/* ----------------------------------------------------------------- Веб-поиск */

function SearchSection({
  settings,
  onUpdated,
  notify,
}: {
  settings: SettingsPayload;
  onUpdated: (settings: SettingsPayload) => void;
  notify: (text: string, tone?: "info" | "success" | "error") => void;
}) {
  const [draft, setDraft] = useState<SearchData>(settings.search);
  const [saving, setSaving] = useState(false);
  const [query, setQuery] = useState("");
  const [running, setRunning] = useState(false);
  const [result, setResult] = useState<SearchResult | null>(null);
  const [history, setHistory] = useState<
    { id: number; query: string; status: string; created_at: string; results: number }[]
  >([]);

  useEffect(() => setDraft(settings.search), [settings.search]);
  const dirty = draft.web_tools_enabled !== settings.search.web_tools_enabled;

  useEffect(() => {
    api.searchHistory().then((items) => setHistory(items.items)).catch(() => undefined);
    api.searchStatus().then((status) => {
      if (status.last) {
        setResult({ ok: true, query: status.last.query, results: status.last.results as never });
      }
    }).catch(() => undefined);
  }, []);

  const save = async () => {
    setSaving(true);
    try {
      const updated = await api.saveSearch({ web_tools_enabled: draft.web_tools_enabled });
      onUpdated({ ...settings, search: updated });
      notify("Настройки поиска сохранены", "success");
    } catch (error) {
      notify((error as Error).message, "error");
    } finally {
      setSaving(false);
    }
  };

  const runSearch = async () => {
    if (!query.trim()) return;
    setRunning(true);
    setResult(null);
    try {
      const found = await api.search(query.trim(), 5);
      setResult(found);
      const items = await api.searchHistory();
      setHistory(items.items);
    } catch (error) {
      notify((error as Error).message, "error");
    } finally {
      setRunning(false);
    }
  };

  return (
    <div>
      <SectionHeader
        title="Веб-поиск"
        subtitle="Фактическая цепочка поисковиков и настоящая выдача без имитации."
        icon={Globe}
      />

      <div className="space-y-4 rounded-2xl border border-line p-4">
        <Toggle
          checked={draft.web_tools_enabled}
          onChange={(value) => setDraft({ ...draft, web_tools_enabled: value })}
          label="Веб-инструменты"
          hint="Поиск и чтение страниц для Lyci и OODA-цикла."
        />
        <div>
          <p className="section-title mb-2">Цепочка провайдеров</p>
          <div className="flex flex-wrap items-center gap-1.5">
            {settings.search.chain.map((provider, index) => (
              <span key={provider} className="flex items-center gap-1.5">
                {index > 0 && <span className="text-faint">→</span>}
                <span className="chip font-mono text-[10px]">{provider}</span>
              </span>
            ))}
          </div>
          <p className="mt-2 text-[11px] leading-relaxed text-faint">
            Первый успешный провайдер отдаёт выдачу. При блокировке включается cooldown и
            следующий шаг цепочки.
          </p>
        </div>
      </div>

      <div className="mt-4 rounded-2xl border border-line p-4">
        <div className="mb-3 flex gap-2">
          <TextInput
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Проверить реальный запрос, например: курс доллара"
            onKeyDown={(event) => {
              if (event.key === "Enter") runSearch();
            }}
          />
          <Button variant="subtle" size="sm" className="h-10 shrink-0" onClick={runSearch} disabled={running}>
            {running ? <Loader2 size={13} className="spin-slow" /> : <Search size={13} />}
            Искать
          </Button>
        </div>

        {result && (
          <div className="space-y-2">
            <p className={`text-[11px] ${result.ok ? "text-success" : "text-danger"}`}>
              {result.ok ? `Найдено: ${result.results.length}` : result.message || "Поиск не удался"}
            </p>
            {result.results.map((item, index) => (
              <a
                key={`${item.url}-${index}`}
                href={item.url}
                target="_blank"
                rel="noreferrer noopener"
                className="block rounded-xl border border-line bg-raised/30 px-3 py-2 transition hover:border-strong"
              >
                <p className="truncate text-xs font-medium text-ink">{item.title || item.url}</p>
                <p className="truncate font-mono text-[10px] text-accent">{item.url}</p>
                {item.snippet && (
                  <p className="mt-1 line-clamp-2 text-[11px] leading-snug text-faint">{item.snippet}</p>
                )}
              </a>
            ))}
          </div>
        )}
      </div>

      {history.length > 0 && (
        <div className="mt-4 rounded-2xl border border-line p-4">
          <p className="section-title mb-2">История поиска (actions_log)</p>
          <div className="max-h-48 space-y-1 overflow-auto">
            {history.map((item) => (
              <div key={item.id} className="flex items-center gap-2 rounded-lg px-2 py-1.5 text-[11px] hover:bg-soft/40">
                <span className={item.status === "succeeded" ? "text-success" : "text-danger"}>
                  <Sparkles size={10} />
                </span>
                <span className="min-w-0 flex-1 truncate text-dim">{item.query}</span>
                <span className="font-mono text-[9px] text-faint">{item.results} рез.</span>
              </div>
            ))}
          </div>
        </div>
      )}

      <SaveRow saving={saving} dirty={dirty} onSave={save} />
    </div>
  );
}
