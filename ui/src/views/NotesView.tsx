import { useEffect, useMemo, useState } from "react";
import { Check, NotebookPen, Pencil, Pin, PinOff, Plus, Search, Trash2 } from "lucide-react";
import { formatDateTime, relativeTime, truncate } from "../lib/format";
import { useLocalStore } from "../store/local";
import { useUiStore } from "../store/ui";
import type { LocalNote } from "../lib/types";
import { MessageText } from "../components/MessageText";
import { TopBar } from "../components/TopBar";
import { Button, EmptyState, Field, Modal, TextArea, TextInput } from "../components/ui";

export function NotesView() {
  const notes = useLocalStore((state) => state.notes);
  const addNote = useLocalStore((state) => state.addNote);
  const updateNote = useLocalStore((state) => state.updateNote);
  const deleteNote = useLocalStore((state) => state.deleteNote);
  const pinned = useLocalStore((state) => state.pinned);
  const pin = useLocalStore((state) => state.pin);
  const unpin = useLocalStore((state) => state.unpin);
  const toast = useUiStore((state) => state.toast);

  const [query, setQuery] = useState("");
  const [selectedId, setSelectedId] = useState<string | null>(notes[0]?.id ?? null);
  const [editing, setEditing] = useState<LocalNote | null>(null);
  const [creating, setCreating] = useState(false);
  const [deleting, setDeleting] = useState<LocalNote | null>(null);

  const [title, setTitle] = useState("");
  const [body, setBody] = useState("");

  useEffect(() => {
    if (selectedId && notes.some((note) => note.id === selectedId)) return;
    setSelectedId(notes[0]?.id ?? null);
  }, [notes, selectedId]);

  const filtered = useMemo(() => {
    const value = query.trim().toLowerCase();
    if (!value) return notes;
    return notes.filter(
      (note) =>
        note.title.toLowerCase().includes(value) || note.body.toLowerCase().includes(value),
    );
  }, [notes, query]);

  const selected = notes.find((note) => note.id === selectedId) || null;

  const openCreate = () => {
    setTitle("");
    setBody("");
    setCreating(true);
  };

  const openEdit = (note: LocalNote) => {
    setTitle(note.title);
    setBody(note.body);
    setEditing(note);
  };

  const submit = () => {
    if (!title.trim() && !body.trim()) {
      toast("Заметка пустая", "error");
      return;
    }
    if (editing) {
      updateNote(editing.id, { title: title.trim() || "Без названия", body });
      toast("Заметка обновлена", "success");
      setEditing(null);
    } else {
      const note = addNote(title, body);
      setSelectedId(note.id);
      toast("Заметка создана", "success");
      setCreating(false);
    }
  };

  const togglePin = (note: LocalNote) => {
    const isPinned = pinned.some((item) => item.kind === "note" && item.targetId === note.id);
    if (isPinned) {
      unpin("note", note.id);
      toast("Заметка откреплена", "info");
    } else {
      pin({ kind: "note", targetId: note.id, label: note.title, hint: truncate(note.body, 90) });
      toast("Заметка закреплена", "success");
    }
  };

  const remove = () => {
    if (!deleting) return;
    deleteNote(deleting.id);
    toast("Заметка удалена", "success");
    setDeleting(null);
  };

  return (
    <div className="flex h-full min-h-0 flex-col">
      <TopBar
        title="Заметки"
        subtitle="Локальные заметки интерфейса: не попадают в RAG и не смешиваются с памятью Lyci"
        actions={
          <Button variant="primary" size="sm" onClick={openCreate}>
            <Plus size={14} /> Новая заметка
          </Button>
        }
      />

      <div className="flex min-h-0 flex-1">
        <div className="flex w-[320px] shrink-0 flex-col border-r border-line">
          <div className="relative p-3">
            <Search size={14} className="pointer-events-none absolute left-6 top-1/2 -translate-y-1/2 text-faint" />
            <TextInput
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder="Поиск по заметкам"
              className="pl-9"
            />
          </div>
          <div className="min-h-0 flex-1 space-y-1 overflow-auto px-2 pb-3">
            {filtered.map((note) => {
              const active = note.id === selectedId;
              const isPinned = pinned.some((item) => item.kind === "note" && item.targetId === note.id);
              return (
                <button
                  key={note.id}
                  type="button"
                  onClick={() => setSelectedId(note.id)}
                  className={`w-full rounded-xl border px-3 py-2.5 text-left transition ${
                    active
                      ? "border-strong bg-raised/70"
                      : "border-transparent hover:border-line hover:bg-soft/50"
                  }`}
                >
                  <span className="flex items-center gap-2">
                    <span className="truncate text-xs font-medium text-ink">{note.title}</span>
                    {isPinned && <Pin size={10} className="ml-auto shrink-0 text-accent" />}
                  </span>
                  <span className="mt-0.5 line-clamp-2 text-[11px] leading-snug text-faint">
                    {truncate(note.body.replace(/\n/g, " "), 120) || "Пустая заметка"}
                  </span>
                  <span className="mt-1 block text-[9px] uppercase tracking-wider text-faint">
                    {relativeTime(note.updatedAt)}
                  </span>
                </button>
              );
            })}
            {filtered.length === 0 && (
              <p className="px-3 py-6 text-center text-xs leading-relaxed text-faint">
                {notes.length === 0 ? "Заметок пока нет." : "Ничего не найдено."}
              </p>
            )}
          </div>
        </div>

        <div className="min-w-0 flex-1 overflow-auto">
          {!selected ? (
            <EmptyState
              icon={<NotebookPen size={22} />}
              title="Заметок пока нет"
              hint="Создай заметку — она сохранится на этом устройстве и не будет отправлена в память ассистента."
              action={
                <Button variant="primary" size="sm" onClick={openCreate}>
                  <Plus size={14} /> Создать заметку
                </Button>
              }
            />
          ) : (
            <article className="mx-auto max-w-3xl px-6 py-6">
              <div className="mb-4 flex flex-wrap items-start gap-3">
                <div className="min-w-0 flex-1">
                  <h2 className="text-xl font-semibold tracking-tight text-ink">{selected.title}</h2>
                  <p className="mt-1 text-[11px] text-faint">
                    создана {formatDateTime(selected.createdAt)} · изменена{" "}
                    {formatDateTime(selected.updatedAt)}
                  </p>
                </div>
                <div className="flex gap-2">
                  <Button variant="subtle" size="sm" onClick={() => togglePin(selected)}>
                    {pinned.some((item) => item.kind === "note" && item.targetId === selected.id) ? (
                      <>
                        <PinOff size={12} /> Открепить
                      </>
                    ) : (
                      <>
                        <Pin size={12} /> Закрепить
                      </>
                    )}
                  </Button>
                  <Button variant="subtle" size="sm" onClick={() => openEdit(selected)}>
                    <Pencil size={12} /> Изменить
                  </Button>
                  <Button
                    variant="ghost"
                    size="sm"
                    className="text-danger"
                    onClick={() => setDeleting(selected)}
                  >
                    <Trash2 size={12} />
                  </Button>
                </div>
              </div>

              <div className="card min-h-[45vh] p-5">
                {selected.body.trim() ? (
                  <MessageText text={selected.body} />
                ) : (
                  <p className="text-sm text-faint">Текст заметки пуст.</p>
                )}
              </div>
            </article>
          )}
        </div>
      </div>

      <Modal
        open={creating || Boolean(editing)}
        onClose={() => {
          setCreating(false);
          setEditing(null);
        }}
        title={editing ? "Изменить заметку" : "Новая заметка"}
        width="min(680px, 94vw)"
      >
        <div className="space-y-4 p-6">
          <Field label="Заголовок">
            <TextInput
              value={title}
              onChange={(event) => setTitle(event.target.value)}
              placeholder="О чём заметка"
              autoFocus
            />
          </Field>
          <Field label="Текст" hint="Поддерживаются **жирный**, `код` и списки с дефисом.">
            <TextArea
              rows={12}
              value={body}
              onChange={(event) => setBody(event.target.value)}
              placeholder="Текст заметки…"
            />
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
        title="Удалить заметку?"
        subtitle={deleting?.title}
        width="min(460px, 92vw)"
      >
        <div className="space-y-4 p-6">
          <p className="text-sm text-dim">Заметка будет удалена с этого устройства без возможности отмены.</p>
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
