import { useState } from "react";
import { Check, FolderKanban, Pencil, Pin, PinOff, Plus, Trash2 } from "lucide-react";
import { formatDate } from "../lib/format";
import { useLocalStore } from "../store/local";
import { useUiStore } from "../store/ui";
import type { LocalProject } from "../lib/types";
import { TopBar } from "../components/TopBar";
import { Button, EmptyState, Field, Modal, TextArea, TextInput } from "../components/ui";

const COLORS = [
  "#55E5D0",
  "#7FB2FF",
  "#FF9EC4",
  "#F0B45C",
  "#7FE0B0",
  "#C6A6FF",
  "#FF8F8F",
  "#91AAA9",
];

export function ProjectsView() {
  const projects = useLocalStore((state) => state.projects);
  const addProject = useLocalStore((state) => state.addProject);
  const updateProject = useLocalStore((state) => state.updateProject);
  const deleteProject = useLocalStore((state) => state.deleteProject);
  const pinned = useLocalStore((state) => state.pinned);
  const pin = useLocalStore((state) => state.pin);
  const unpin = useLocalStore((state) => state.unpin);
  const toast = useUiStore((state) => state.toast);

  const [editing, setEditing] = useState<LocalProject | null>(null);
  const [creating, setCreating] = useState(false);
  const [deleting, setDeleting] = useState<LocalProject | null>(null);

  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [color, setColor] = useState(COLORS[0]);

  const openCreate = () => {
    setName("");
    setDescription("");
    setColor(COLORS[0]);
    setCreating(true);
  };

  const openEdit = (project: LocalProject) => {
    setName(project.name);
    setDescription(project.description);
    setColor(project.color || COLORS[0]);
    setEditing(project);
  };

  const submit = () => {
    if (!name.trim()) {
      toast("Укажи название проекта", "error");
      return;
    }
    if (editing) {
      updateProject(editing.id, { name: name.trim(), description, color });
      toast("Проект обновлён", "success");
      setEditing(null);
    } else {
      addProject(name, description, color);
      toast("Проект создан", "success");
      setCreating(false);
    }
  };

  const togglePin = (project: LocalProject) => {
    const isPinned = pinned.some((item) => item.kind === "project" && item.targetId === project.id);
    if (isPinned) {
      unpin("project", project.id);
      toast("Проект откреплён", "info");
    } else {
      pin({ kind: "project", targetId: project.id, label: project.name, hint: project.description });
      toast("Проект закреплён", "success");
    }
  };

  const remove = () => {
    if (!deleting) return;
    deleteProject(deleting.id);
    toast("Проект удалён", "success");
    setDeleting(null);
  };

  return (
    <div className="flex h-full min-h-0 flex-col">
      <TopBar
        title="Проекты"
        subtitle="Локальное UI-состояние: хранится на этом устройстве, не в RAG-памяти"
        actions={
          <Button variant="primary" size="sm" onClick={openCreate}>
            <Plus size={14} /> Новый проект
          </Button>
        }
      />

      <div className="min-h-0 flex-1 overflow-auto">
        <div className="mx-auto max-w-5xl px-5 py-6">
          {projects.length === 0 ? (
            <div className="card">
              <EmptyState
                icon={<FolderKanban size={22} />}
                title="Проектов пока нет"
                hint="Создай проект, чтобы группировать заметки и закреплять важное. Данные остаются в localStorage интерфейса."
                action={
                  <Button variant="primary" size="sm" onClick={openCreate}>
                    <Plus size={14} /> Создать проект
                  </Button>
                }
              />
            </div>
          ) : (
            <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
              {projects.map((project) => {
                const isPinned = pinned.some(
                  (item) => item.kind === "project" && item.targetId === project.id,
                );
                return (
                  <article key={project.id} className="card hoverable flex flex-col p-4">
                    <div className="flex items-start gap-3">
                      <span
                        className="mt-0.5 flex h-9 w-9 shrink-0 items-center justify-center rounded-xl border border-line"
                        style={{ background: `${project.color}1f`, color: project.color }}
                      >
                        <FolderKanban size={16} />
                      </span>
                      <div className="min-w-0 flex-1">
                        <h3 className="truncate text-sm font-medium text-ink">{project.name}</h3>
                        <p className="text-[10px] uppercase tracking-wider text-faint">
                          создан {formatDate(project.createdAt)}
                        </p>
                      </div>
                      <button
                        type="button"
                        className={`icon-btn h-8 w-8 ${isPinned ? "text-accent" : ""}`}
                        onClick={() => togglePin(project)}
                        title={isPinned ? "Открепить" : "Закрепить"}
                      >
                        {isPinned ? <PinOff size={13} /> : <Pin size={13} />}
                      </button>
                    </div>

                    <p className="mt-3 line-clamp-4 flex-1 text-[12px] leading-relaxed text-dim">
                      {project.description || "Без описания"}
                    </p>

                    <div className="mt-4 flex gap-2 border-t border-line pt-3">
                      <Button variant="subtle" size="sm" onClick={() => openEdit(project)}>
                        <Pencil size={12} /> Изменить
                      </Button>
                      <Button
                        variant="ghost"
                        size="sm"
                        className="text-danger"
                        onClick={() => setDeleting(project)}
                      >
                        <Trash2 size={12} /> Удалить
                      </Button>
                    </div>
                  </article>
                );
              })}
            </div>
          )}
        </div>
      </div>

      <Modal
        open={creating || Boolean(editing)}
        onClose={() => {
          setCreating(false);
          setEditing(null);
        }}
        title={editing ? "Изменить проект" : "Новый проект"}
        width="min(560px, 94vw)"
      >
        <div className="space-y-4 p-6">
          <Field label="Название">
            <TextInput
              value={name}
              onChange={(event) => setName(event.target.value)}
              placeholder="Например: Lyci Desktop 2.0"
              autoFocus
            />
          </Field>
          <Field label="Описание">
            <TextArea
              rows={4}
              value={description}
              onChange={(event) => setDescription(event.target.value)}
              placeholder="Что входит в проект, какие задачи и заметки важны"
            />
          </Field>
          <Field label="Цвет">
            <div className="flex flex-wrap gap-2">
              {COLORS.map((option) => (
                <button
                  key={option}
                  type="button"
                  onClick={() => setColor(option)}
                  className={`flex h-8 w-8 items-center justify-center rounded-lg border-2 transition ${
                    color === option ? "border-ink" : "border-transparent"
                  }`}
                  style={{ background: `${option}2b`, color: option }}
                  title={option}
                >
                  {color === option && <Check size={14} />}
                </button>
              ))}
            </div>
          </Field>
          <div className="flex justify-end gap-2 border-t border-line pt-4">
            <Button
              variant="ghost"
              onClick={() => {
                setCreating(false);
                setEditing(null);
              }}
            >
              Отмена
            </Button>
            <Button variant="primary" onClick={submit}>
              <Check size={14} /> Сохранить
            </Button>
          </div>
        </div>
      </Modal>

      <Modal
        open={Boolean(deleting)}
        onClose={() => setDeleting(null)}
        title="Удалить проект?"
        subtitle={deleting?.name}
        width="min(460px, 92vw)"
      >
        <div className="space-y-4 p-6">
          <p className="text-sm text-dim">
            Проект и его закрепление будут удалены из локального UI-состояния. Заметки не удаляются.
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
