import assert from "node:assert/strict";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";

async function load(entry) {
  const result = await build({
    absWorkingDir: fileURLToPath(new URL("..", import.meta.url)),
    entryPoints: [entry], bundle: true, write: false, format: "esm", platform: "node",
    define: { "process.env.NODE_ENV": '"production"' },
  });
  return import(`data:text/javascript;base64,${Buffer.from(result.outputFiles[0].contents).toString("base64")}`);
}

const { startEventStream } = await load("src/lib/eventStream.ts");
const flush = async () => { for (let i = 0; i < 6; i++) await Promise.resolve(); };
const state = (session = "session-a", cursor = 5) => ({
  session_id: session, cursor, messages: [], busy: false, status: "Готова",
  voice: "idle", emotion: "neutral", confirms: [],
});

class Socket {
  closed = false;
  close() { this.closed = true; }
  message(event) { this.onmessage?.({ data: JSON.stringify(event) }); }
  disconnect(code = 1006) { this.onclose?.({ code }); }
}

function setup(t, snapshot = async () => state()) {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const sockets = [], restored = [], received = [], statuses = [];
  const stop = startEventStream({
    snapshot, restore: (s) => restored.push(s), event: (e) => received.push(e),
    connection: (s) => statuses.push(s),
    open: (session, after) => {
      const socket = new Socket();
      sockets.push({ socket, session, after });
      return socket;
    },
  });
  t.after(stop);
  return { stop, sockets, restored, received, statuses };
}

test("reconnect resumes the cursor, deduplicates replay, and ignores stale sockets", async (t) => {
  const result = setup(t);
  await flush();
  const first = result.sockets[0].socket;
  first.message({ type: "hello", data: { session_id: "session-a" } });
  first.message({ type: "chat.assistant", session_id: "session-a", seq: 6, data: { text: "reply" } });
  first.message({ type: "chat.assistant", session_id: "session-a", seq: 6, data: { text: "reply" } });
  first.disconnect();
  first.disconnect();
  t.mock.timers.tick(1500);
  await flush();
  assert.equal(result.sockets.length, 2, "only one retry may be scheduled");
  assert.equal(result.sockets[1].after, 6);
  assert.equal(result.restored.length, 1, "short outages use replay");
  first.message({ type: "chat.user", session_id: "session-a", seq: 7 });
  assert.deepEqual(result.received.map((e) => e.type), ["hello", "chat.assistant"]);
  const second = result.sockets[1].socket;
  second.message({ type: "chat.user", session_id: "session-a", seq: 7 });
  assert.equal(result.received.length, 3);
});

test("a gap and a backend restart restore state before accepting another stream", async (t) => {
  let calls = 0;
  const result = setup(t, async () => ++calls === 1 ? state() : state("session-b", 22));
  await flush();
  const first = result.sockets[0].socket;
  first.message({ type: "chat.user", session_id: "session-a", seq: 8 });
  assert.equal(first.closed, true);
  assert.equal(result.received.length, 0);
  t.mock.timers.tick(1500);
  await flush();
  assert.equal(result.restored.length, 2);
  assert.equal(result.sockets[1].session, "session-b");
  assert.equal(result.sockets[1].after, 22);
  result.sockets[1].socket.message({ type: "hello", data: { session_id: "session-c" } });
  t.mock.timers.tick(2200);
  await flush();
  assert.equal(calls, 3);
});

test("expired replay requires a fresh snapshot and stop suppresses late callbacks", async (t) => {
  const result = setup(t);
  await flush();
  result.sockets[0].socket.message({ type: "resync.required" });
  t.mock.timers.tick(1500);
  await flush();
  assert.equal(result.restored.length, 2);
  result.stop();
  const last = result.sockets[1].socket;
  last.message({ type: "hello", data: { session_id: "session-a" } });
  last.disconnect();
  t.mock.timers.tick(10000);
  await flush();
  assert.equal(result.sockets.length, 2);
  assert.equal(result.received.length, 0);
});

test("unmount aborts a pending snapshot and never opens a late socket", async (t) => {
  let resolve, signal;
  const result = setup(t, (s) => { signal = s; return new Promise((r) => { resolve = r; }); });
  result.stop();
  assert.equal(signal.aborted, true);
  resolve(state());
  await flush();
  assert.equal(result.sockets.length, 0);
  assert.equal(result.restored.length, 0);
});

test("explicit resync discards a stale in-flight snapshot and uses one new cursor", async (t) => {
  let resolve, calls = 0;
  const result = setup(t, () => ++calls === 1 ? new Promise((r) => { resolve = r; }) : Promise.resolve(state("new", 12)));
  result.stop.resync();
  resolve(state("stale", 1));
  await flush();
  assert.equal(result.restored.length, 0);
  t.mock.timers.tick(1500);
  await flush();
  assert.deepEqual(result.restored.map((s) => s.session_id), ["new"]);
  assert.equal(result.sockets[0].after, 12);
});

test("an unreadable event forces resync rather than silently skipping a message", async (t) => {
  const result = setup(t);
  await flush();
  result.sockets[0].socket.onmessage({ data: "invalid JSON" });
  assert.equal(result.sockets[0].socket.closed, true);
  t.mock.timers.tick(1500);
  await flush();
  assert.equal(result.restored.length, 2);
});

for (const newToken of ["new-token-1234567890", "custom"]) {
  test(`a rotated bootstrap token (${newToken.length} characters) retries only the snapshot GET`, async (t) => {
    const originalFetch = globalThis.fetch, originalWindow = globalThis.window;
    t.after(() => { globalThis.fetch = originalFetch; globalThis.window = originalWindow; });
    globalThis.window = { __LYCI_TOKEN__: "old-token" };
    const { api } = await load("src/lib/api.ts");
    const calls = [];
    globalThis.fetch = async (path, init) => {
      calls.push(path);
      assert.ok(!init.method || init.method === "GET");
      if (path === "/") return new Response(`<script>window.__LYCI_TOKEN__=${JSON.stringify(newToken)};</script>`);
      if (calls.length === 1) return Response.json({}, { status: 401 });
      assert.equal(init.headers["X-Lyci-Token"], newToken);
      return Response.json(state("restarted", 0));
    };
    assert.equal((await api.state(new AbortController().signal)).session_id, "restarted");
    assert.deepEqual(calls, ["/api/state", "/", "/api/state"]);
  });
}

test("state restoration preserves an unacknowledged message without duplication", async () => {
  const { useChatStore } = await load("src/store/chat.ts");
  useChatStore.getState().addOutgoingUser("draft sent once");
  useChatStore.getState().restore(state());
  assert.equal(useChatStore.getState().messages.length, 1);
  const snapshot = { ...state(), messages: [
    { role: "user", text: "draft sent once" }, { role: "assistant", text: "reply" },
  ] };
  useChatStore.getState().restore(snapshot);
  assert.equal(useChatStore.getState().messages.length, 2);
  assert.equal(useChatStore.getState().pendingUserText, null);
  assert.equal(useChatStore.getState().busy, false);
});

test("late HTTP completion of a cancelled request never adds an answer or clears newer work", async () => {
  const { useChatStore } = await load("src/store/chat.ts");
  const chat = useChatStore.getState();
  chat.clear();
  chat.addOutgoingUser("first", "cancelled-request");
  chat.applyRequest({ request_id: "cancelled-request", state: "cancelling" });
  assert.equal(useChatStore.getState().busy, true);
  chat.applyRequest({ request_id: "cancelled-request", state: "cancelled" });
  chat.addOutgoingUser("second", "new-request");
  chat.applyRequest({ request_id: "cancelled-request", state: "completed", reply: "late answer" });
  assert.equal(useChatStore.getState().busy, true);
  assert.equal(useChatStore.getState().activeRequest.request_id, "new-request");
  assert.ok(!useChatStore.getState().messages.some((m) => m.text === "late answer"));
  chat.applyRequest({ request_id: "new-request", state: "completed", reply: "fresh" });
  chat.applyRequest({ request_id: "new-request", state: "completed", reply: "fresh" });
  assert.equal(useChatStore.getState().messages.filter((m) => m.text === "fresh").length, 1);
});

test("restored cancellation keeps busy until terminal state and acknowledges messages by id", async () => {
  const { useChatStore } = await load("src/store/chat.ts");
  const chat = useChatStore.getState();
  chat.clear();
  chat.addOutgoingUser("same text", "new-id");
  chat.restore({ ...state(), busy: true, active_request: { request_id: "new-id", state: "cancelling" },
    messages: [{ role: "user", text: "same text", request_id: "older-id" }] });
  assert.equal(useChatStore.getState().messages.length, 2, "an older identical message is not an acknowledgement");
  assert.equal(useChatStore.getState().busy, true);
  assert.equal(useChatStore.getState().activeRequest.state, "cancelling");
  assert.ok(useChatStore.getState().cancelledRequests.includes("new-id"));
  chat.applyRequest({ request_id: "new-id", state: "cancelled" });
  assert.equal(useChatStore.getState().busy, false);
});

test("restored confirmations exclude expired requests and resolve by exact id", async (t) => {
  const originalStorage = globalThis.localStorage, originalWindow = globalThis.window;
  t.after(() => { globalThis.localStorage = originalStorage; globalThis.window = originalWindow; });
  globalThis.localStorage = { getItem: () => null, setItem() {}, removeItem() {} };
  globalThis.window = { localStorage: globalThis.localStorage };
  const { useUiStore } = await load("src/store/ui.ts");
  const store = useUiStore.getState();
  store.replaceConfirms([
    { id: "expired", expires_at: Date.now() / 1000 - 1 },
    { id: "first", expires_at: Date.now() / 1000 + 60 },
    { id: "second", expires_at: Date.now() / 1000 + 60 },
  ]);
  assert.equal(useUiStore.getState().confirm.id, "first");
  store.dismissConfirm("second");
  assert.equal(useUiStore.getState().confirm.id, "first", "stale resolution must not close another dialog");
  store.dismissConfirm("first");
  assert.equal(useUiStore.getState().confirm, null);
});
