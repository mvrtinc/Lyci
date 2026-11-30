import assert from "node:assert/strict";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";

test("real event handling clears cancelled confirmations and preserves the newer request", async (t) => {
  globalThis.localStorage = { getItem: () => null, setItem() {}, removeItem() {} };
  globalThis.window = { localStorage: globalThis.localStorage, dispatchEvent() {} };
  globalThis.location = { protocol: "http:", host: "localhost" };
  globalThis.CustomEvent = class { constructor(type) { this.type = type; } };
  window.addEventListener = () => {};
  window.removeEventListener = () => {};
  const sockets = [];
  globalThis.WebSocket = class {
    constructor() { sockets.push(this); }
    close() {}
  };
  globalThis.fetch = async (path) => Response.json(path === "/api/state" ? {
    session_id: "hook-test", cursor: 0, messages: [], busy: false,
    status: "Готова", voice: "idle", emotion: "neutral", confirms: [], active_request: null,
  } : path === "/api/health" ? { database: { connected: false }, ws_clients: 0 }
    : path === "/api/sessions" ? { items: [] } : { user: null, counts: {} });

  const root = fileURLToPath(new URL("..", import.meta.url));
  const bundle = await build({
    absWorkingDir: root,
    stdin: { contents: 'export { useRealtime } from "./src/hooks/useRealtime"; export { useChatStore } from "./src/store/chat"; export { useUiStore } from "./src/store/ui";',
      resolveDir: root, loader: "ts" },
    bundle: true, write: false, format: "esm", platform: "node",
    define: { "process.env.NODE_ENV": '"production"' },
    plugins: [{ name: "effect-harness", setup(build) {
      build.onResolve({ filter: /^react$/ }, () => ({ path: "react", namespace: "harness" }));
      build.onLoad({ filter: /.*/, namespace: "harness" }, () => ({
        contents: "export function useEffect(effect) { globalThis.hookCleanup = effect(); } export default {};",
        loader: "js",
      }));
    } }],
  });
  const { useRealtime, useChatStore, useUiStore } = await import(
    `data:text/javascript;base64,${Buffer.from(bundle.outputFiles[0].contents).toString("base64")}`
  );
  useRealtime();
  t.after(() => globalThis.hookCleanup?.());
  for (let i = 0; i < 4; i++) await new Promise(setImmediate);
  assert.equal(sockets.length, 1);
  let sequence = 0;
  const send = (type, data) => sockets[0].onmessage({ data: JSON.stringify({
    type, data, session_id: "hook-test", seq: ++sequence,
  }) });
  send("turn.started", { request_id: "first", state: "running" });
  send("confirm.request", { request_id: "first", id: "approval", action: "write",
    expires_at: Date.now() / 1000 + 60 });
  assert.equal(useUiStore.getState().confirm.id, "approval");
  send("turn.cancelling", { request_id: "first", state: "cancelling" });
  send("confirm.resolved", { request_id: "first", id: "approval" });
  assert.equal(useUiStore.getState().confirm, null, "cleanup events must survive cancellation filtering");
  send("chat.assistant", { request_id: "first", text: "late answer" });
  send("turn.cancelled", { request_id: "first", state: "cancelled" });
  send("turn.started", { request_id: "second", state: "running" });
  send("chat.status", { request_id: "second", text: "Думаю..." });
  send("voice.state", { request_id: "first", state: "idle" });
  send("chat.status", { text: "Готов" });
  send("turn.completed", { request_id: "first", state: "completed", reply: "late answer" });
  assert.equal(useChatStore.getState().busy, true);
  assert.equal(useChatStore.getState().voiceState, "thinking");
  send("turn.completed", { request_id: "second", state: "completed", reply: "fresh answer" });
  assert.equal(useChatStore.getState().busy, false);
  assert.deepEqual(useChatStore.getState().messages.map((m) => m.text), ["fresh answer"]);

  await t.test("a restarted backend reconciles the interrupted ID using GET without replaying the command", async () => {
    globalThis.hookCleanup();
    useChatStore.getState().clear();
    useChatStore.getState().addOutgoingUser("create a file", "crashed");
    const requests = [];
    globalThis.fetch = async (path, init) => {
      requests.push({ path, method: init?.method || "GET" });
      if (path === "/api/state") return Response.json({
        session_id: "restarted", cursor: 0, messages: [], busy: false,
        status: "Готова", voice: "idle", emotion: "neutral", confirms: [], active_request: null,
      });
      if (path === "/api/chat/requests/crashed") return Response.json({
        request_id: "crashed", state: "interrupted", source: "chat",
        recovery_reason: "process_restart", actions: [{ action: "system.create_file", state: "unknown" }],
      });
      return Response.json(path === "/api/health" ? { database: { connected: false } }
        : path === "/api/sessions" ? { items: [] } : { user: null, counts: {} });
    };
    useRealtime();
    for (let i = 0; i < 6; i++) await new Promise(setImmediate);
    assert.equal(useChatStore.getState().activeRequest, null);
    assert.equal(useChatStore.getState().busy, false);
    assert.match(useChatStore.getState().statusText, /прерван перезапуском/);
    assert.deepEqual(useChatStore.getState().messages.map((m) => m.text), ["create a file"]);
    assert.ok(requests.some((r) => r.path === "/api/chat/requests/crashed"));
    assert.ok(requests.every((r) => r.method === "GET"));
  });
});
