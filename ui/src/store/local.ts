import { create } from "zustand";
import { persist } from "zustand/middleware";
import type { LocalNote, LocalProject, PinnedItem } from "../lib/types";

let seed = 0;
const id = (prefix: string) =>
  `${prefix}-${Date.now().toString(36)}-${(++seed).toString(36)}`;

interface LocalState {
  notes: LocalNote[];
  projects: LocalProject[];
  pinned: PinnedItem[];

  addNote: (title: string, body: string) => LocalNote;
  updateNote: (noteId: string, patch: Partial<Pick<LocalNote, "title" | "body">>) => void;
  deleteNote: (noteId: string) => void;

  addProject: (name: string, description: string, color: string) => LocalProject;
  updateProject: (
    projectId: string,
    patch: Partial<Pick<LocalProject, "name" | "description" | "color">>,
  ) => void;
  deleteProject: (projectId: string) => void;

  pin: (item: Omit<PinnedItem, "id" | "createdAt">) => void;
  unpin: (kind: PinnedItem["kind"], targetId: string) => void;
  isPinned: (kind: PinnedItem["kind"], targetId: string) => boolean;
}

export const useLocalStore = create<LocalState>()(
  persist(
    (set, get) => ({
      notes: [],
      projects: [],
      pinned: [],

      addNote: (title, body) => {
        const stamp = new Date().toISOString();
        const note: LocalNote = {
          id: id("note"),
          title: title.trim() || "Без названия",
          body,
          createdAt: stamp,
          updatedAt: stamp,
        };
        set((state) => ({ notes: [note, ...state.notes] }));
        return note;
      },

      updateNote: (noteId, patch) =>
        set((state) => ({
          notes: state.notes.map((note) =>
            note.id === noteId
              ? { ...note, ...patch, updatedAt: new Date().toISOString() }
              : note,
          ),
        })),

      deleteNote: (noteId) =>
        set((state) => ({
          notes: state.notes.filter((note) => note.id !== noteId),
          pinned: state.pinned.filter(
            (item) => !(item.kind === "note" && item.targetId === noteId),
          ),
        })),

      addProject: (name, description, color) => {
        const stamp = new Date().toISOString();
        const project: LocalProject = {
          id: id("project"),
          name: name.trim() || "Новый проект",
          description,
          color,
          createdAt: stamp,
          updatedAt: stamp,
        };
        set((state) => ({ projects: [project, ...state.projects] }));
        return project;
      },

      updateProject: (projectId, patch) =>
        set((state) => ({
          projects: state.projects.map((project) =>
            project.id === projectId
              ? { ...project, ...patch, updatedAt: new Date().toISOString() }
              : project,
          ),
        })),

      deleteProject: (projectId) =>
        set((state) => ({
          projects: state.projects.filter((project) => project.id !== projectId),
          pinned: state.pinned.filter(
            (item) => !(item.kind === "project" && item.targetId === projectId),
          ),
        })),

      pin: (item) => {
        const key = `${item.kind}:${item.targetId}`;
        if (get().pinned.some((entry) => entry.id === key)) return;
        set((state) => ({
          pinned: [
            { ...item, id: key, createdAt: new Date().toISOString() },
            ...state.pinned,
          ],
        }));
      },

      unpin: (kind, targetId) =>
        set((state) => ({
          pinned: state.pinned.filter(
            (item) => item.id !== `${kind}:${targetId}`,
          ),
        })),

      isPinned: (kind, targetId) =>
        get().pinned.some((item) => item.id === `${kind}:${targetId}`),
    }),
    { name: "lyci.local" },
  ),
);
