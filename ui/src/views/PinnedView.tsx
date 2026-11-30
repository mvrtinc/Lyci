import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { FolderKanban, MessageSquare, NotebookPen, Pin, PinOff, ArrowUpRight } from "lucide-react";
import { formatDateTime } from "../lib/format";
import { useLocalStore } from "../store/local";
import { useUiStore } from "../store/ui";
import type { PinnedItem } from "../lib/types";
import { MessageText } from "../components/MessageText";
import { TopBar } from "../components/TopBar";
import { Button, EmptyState, Modal } from "../components/ui";

const KINDS = [
  { key: "all", label: "Все" },
  { key: "note", label: "Заметки" },
  { key: "project", label: "Проекты" },
  { key: "session", label: "Сессии" },
] as const;

export function PinnedView() {
  const navigate = useNavigate();
  const pinned = useLocalStore((state) => state.pinned);
  const unpin = useLocalStore((state) => state.unpin);
  const notes = useLocalStore((state) => state.notes);
  const projects = useLocalStore((state) => state.projects);
  const toast = useUiStore((state) => state.toast);

  const [filter, setFilter] = useState<(typeof KINDS)[number]["key"]>("all");
  const [preview, setPreview] = useState<PinnedItem | null>(null);

  const items = filter === "all" ? pinned : pinned.filter((item) => item.kind === filter);

  const open = (item: PinnedItem) => {
    if (item.kind === "session") {
      navigate(`/archive/${item.targetId}`);
      return;
    }
    setPreview(item);
  };

  const unpinItem = (item: PinnedItem) => {
    unpin(item.kind, item.targetId);
    toast("Откреплено", "info");
  };

  const previewNote = preview?.kind === "note" ? notes.find((note) => note.id === preview.targetId) : null;
  const previewProject =
    preview?.kind === "project" ? projects.find((project) => project.id === preview.targetId) : null;

  return (
    <div className="flex h-full min-h-0 flex-col">
      <TopBar
        title="Закреплённые"
        subtitle="Быстрый доступ к заметкам, проектам и сессиям — локально, без копирования данных"
        actions={
          <div className="hidden items-center gap-1 rounded-xl border border-line p-1 md:flex">
            {KINDS.map((kind) => (
              <button
                key={kind.key}
                type="button"
                onClick={() => setFilter(kind.key)}
                className={`rounded-lg px-2.5 py-1 text-[11px] transition ${
                  filter === kind.key ? "bg-accentSoft text-ink" : "text-faint hover:text-ink"
                }`}
              >
                {kind.label}
              </button>
            ))}
          </div>
        }
      />

      <div className="min-h-0 flex-1 overflow-auto">
        <div className="mx-auto max-w-4xl px-5 py-6">
          {items.length === 0 ? (
            <div className="card">
              <EmptyState
                icon={<Pin size={22} />}
                title="Закреплённых элементов нет"
                hint="Нажми «Закрепить» в заметке, проекте или архиве — элемент появится здесь."
                action={
                  <Button variant="subtle" size="sm" onClick={() => navigate("/notes")}>
                    <NotebookPen size={13} /> Перейти к заметкам
                  </Button>
                }
              />
            </div>
          ) : (
            <div className="space-y-2">
              {items.map((item) => (
                <article
                  key={item.id}
                  className="card hoverable flex items-center gap-3 p-3.5"
                >
                  <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl border border-line bg-raised/50">
                    {item.kind === "note" ? (
                      <NotebookPen size={15} className="text-accent" />
                    ) : item.kind === "project" ? (
                      <FolderKanban size={15} className="text-dim" />
                    ) : (
                      <MessageSquare size={15} className="text-dim" />
                    )}
                  </span>
                  <button type="button" className="min-w-0 flex-1 text-left" onClick={() => open(item)}>
                    <p className="truncate text-sm font-medium text-ink">{item.label}</p>
                    <p className="truncate text-[11px] text-faint">
                      {item.hint || kindLabel(item.kind)} · закреплено {formatDateTime(item.createdAt)}
                    </p>
                  </button>
                  <button
                    type="button"
                    className="icon-btn"
                    onClick={() => open(item)}
                    title="Открыть"
                  >
                    <ArrowUpRight size={14} />
                  </button>
                  <button
                    type="button"
                    className="icon-btn"
                    onClick={() => unpinItem(item)}
                    title="Открепить"
                  >
                    <PinOff size={14} />
                  </button>
                </article>
              ))}
            </div>
          )}
        </div>
      </div>

      <Modal
        open={Boolean(preview)}
        onClose={() => setPreview(null)}
        title={preview?.label || ""}
        subtitle={preview ? kindLabel(preview.kind) : undefined}
        width="min(720px, 94vw)"
      >
        <div className="space-y-4 p-6">
          {previewNote && (
            <>
              <p className="text-[11px] text-faint">
                изменена {formatDateTime(previewNote.updatedAt)}
              </p>
              <div className="card p-4">
                <MessageText text={previewNote.body || "Текст заметки пуст."} />
              </div>
              <div className="flex justify-end gap-2">
                <Button variant="ghost" onClick={() => setPreview(null)}>
                  Закрыть
                </Button>
                <Button
                  variant="subtle"
                  onClick={() => {
                    setPreview(null);
                    navigate("/notes");
                  }}
                >
                  <NotebookPen size={13} /> К заметкам
                </Button>
              </div>
            </>
          )}

          {previewProject && (
            <>
              <p className="text-sm leading-relaxed text-dim">
                {previewProject.description || "Без описания"}
              </p>
              <div className="flex justify-end gap-2">
                <Button variant="ghost" onClick={() => setPreview(null)}>
                  Закрыть
                </Button>
                <Button
                  variant="subtle"
                  onClick={() => {
                    setPreview(null);
                    navigate("/projects");
                  }}
                >
                  <FolderKanban size={13} /> К проектам
                </Button>
              </div>
            </>
          )}
        </div>
      </Modal>
    </div>
  );
}

function kindLabel(kind: PinnedItem["kind"]): string {
  if (kind === "note") return "заметка";
  if (kind === "project") return "проект";
  if (kind === "session") return "сессия";
  return "сообщение";
}
