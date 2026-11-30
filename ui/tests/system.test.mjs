import assert from "node:assert/strict";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";

// Exercise the real store and HTTP client without a browser or a live database.
const bundle = await build({
  absWorkingDir: fileURLToPath(new URL("..", import.meta.url)),
  entryPoints: ["src/store/system.ts"],
  bundle: true,
  write: false,
  format: "esm",
  platform: "node",
  define: { "process.env.NODE_ENV": '"production"' },
});
const { useSystemStore } = await import(
  `data:text/javascript;base64,${Buffer.from(bundle.outputFiles[0].contents).toString("base64")}`
);

function reset(t) {
  const originalFetch = globalThis.fetch;
  t.after(() => { globalThis.fetch = originalFetch; });
  useSystemStore.setState({ health: null, healthError: "", profile: null, profileError: "" });
  return useSystemStore.getState();
}

test("profile recovers when the database becomes ready after startup", async (t) => {
  const store = reset(t);
  let connected = false;
  let profileCalls = 0;
  const profile = { user: { name: "Test" }, counts: { facts: 3, goals: 1 } };
  globalThis.fetch = async (path) => {
    if (path === "/api/health") return Response.json({ database: { connected } });
    assert.equal(path, "/api/memory/profile");
    profileCalls++;
    return connected ? Response.json(profile) : Response.json({ detail: "Starting" }, { status: 503 });
  };

  await store.refreshProfile();
  assert.equal(useSystemStore.getState().profileError, "Starting");
  await store.refreshHealth();
  assert.equal(profileCalls, 1, "wait for database readiness before retrying");

  connected = true;
  await store.refreshHealth();
  assert.deepEqual(useSystemStore.getState().profile, profile);
  assert.equal(useSystemStore.getState().profileError, "");
  await store.refreshHealth();
  assert.equal(profileCalls, 2, "do not reload an already healthy profile on every heartbeat");
});

test("a profile failure does not hide successful health and can be retried", async (t) => {
  const store = reset(t);
  let fail = true;
  globalThis.fetch = async (path) => {
    if (path === "/api/health") return Response.json({ database: { connected: true } });
    assert.equal(path, "/api/memory/profile");
    if (fail) throw new Error("Connection interrupted");
    return Response.json({ user: { name: "Test" } });
  };
  await store.refreshHealth();
  assert.equal(useSystemStore.getState().health.database.connected, true);
  assert.equal(useSystemStore.getState().healthError, "");
  assert.match(useSystemStore.getState().profileError, /Connection interrupted/);
  fail = false;
  await store.refreshHealth();
  assert.equal(useSystemStore.getState().profileError, "");
  assert.equal(useSystemStore.getState().profile.user.name, "Test");
});
