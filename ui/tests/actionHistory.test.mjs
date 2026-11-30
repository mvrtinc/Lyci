import assert from "node:assert/strict";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";

test("action history uses GET, retries a failed lookup and shows an uncertain outcome", async () => {
  globalThis.window = {};
  globalThis.historyState = { cursor: 0, values: [] };
  const bundle = await build({
    absWorkingDir: fileURLToPath(new URL("..", import.meta.url)),
    entryPoints: ["src/components/ActionHistory.tsx"], bundle: true, write: false,
    format: "esm", platform: "node", jsx: "automatic", define: { "process.env.NODE_ENV": '"production"' },
    plugins: [{ name: "state-harness", setup(build) {
      build.onResolve({ filter: /^react$/ }, () => ({ path: "react", namespace: "harness" }));
      build.onResolve({ filter: /^react\/jsx-runtime$/ }, () => ({ path: "jsx", namespace: "harness" }));
      build.onLoad({ filter: /.*/, namespace: "harness" }, (args) => ({ loader: "js", contents: args.path === "jsx"
        ? `export const Fragment = Symbol.for('test.fragment'); export const jsx = (type, props) => ({ type, props }); export const jsxs = jsx;`
        : `
        export function useState(initial) {
          const state = globalThis.historyState, index = state.cursor++;
          if (!(index in state.values)) state.values[index] = initial;
          return [state.values[index], value => { state.values[index] = value; }];
        }` }));
    } }],
  });
  const { ActionHistory } = await import(`data:text/javascript;base64,${Buffer.from(bundle.outputFiles[0].contents).toString("base64")}`);
  const render = () => { historyState.cursor = 0; return ActionHistory({ id: "action-id" }); };
  const children = (node) => node?.props?.children || [];
  const nodes = (node) => Array.isArray(node) ? node.flatMap(nodes) : node && typeof node === "object" ? [node, ...nodes(children(node))] : [];
  const text = (node) => Array.isArray(node) ? node.map(text).join(" ") : node && typeof node === "object" ? text(children(node)) : String(node || "");
  let calls = 0;
  globalThis.fetch = async (path, init) => {
    assert.equal(path, "/api/automation/actions/action-id/trace");
    assert.equal(init?.method || "GET", "GET");
    if (++calls === 1) return Response.json({ detail: "Temporarily unavailable" }, { status: 503 });
    return Response.json({ action: { state: "unknown", events: [
      { kind: "action.unknown", created_at: "2026-11-30T12:00:03Z" },
    ] }, local: { actions: [], approvals: [], events: [
      { kind: "approval.approved", created_at: "2026-11-30T12:00:01Z" },
    ] } });
  };
  const click = () => nodes(render()).find((node) => node.type === "button").props.onClick();
  click(); await new Promise(setImmediate);
  assert.match(text(render()), /Temporarily unavailable/);
  click(); click(); await new Promise(setImmediate);
  const content = text(render());
  assert.match(content, /Результат неизвестен/);
  assert.match(content, /Разрешено/);
  assert.equal(calls, 2);
});
