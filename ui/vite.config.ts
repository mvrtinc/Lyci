import { defineConfig, type Plugin } from "vite";
import react from "@vitejs/plugin-react";
import fs from "node:fs";
import http from "node:http";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import type { IncomingMessage, Server, ServerResponse } from "node:http";

/**
 * Порт backend читаем из runtime.json **на каждый запрос**: при перезапуске
 * backend занимает первый свободный порт из 8765–8784, и статическое значение,
 * прочитанное один раз при старте Vite, приводит к ECONNREFUSED.
 */
function runtime(): { port: number; token: string } {
  const base = process.env.LOCALAPPDATA || path.join(os.homedir(), "AppData", "Local");
  const file = process.env.LYCI_RUNTIME_FILE || path.join(base, "Lyci", "runtime.json");
  try {
    const data = JSON.parse(fs.readFileSync(file, "utf8"));
    return { port: Number(data.port) || 8765, token: String(data.token || "") };
  } catch {
    return { port: Number(process.env.LYCI_PORT) || 8765, token: "" };
  }
}

/** Заголовки «хоп-в-хоп»: их переопределяет сам TCP/HTTP-стек. */
const HOP_BY_HOP = new Set([
  "connection",
  "keep-alive",
  "proxy-authenticate",
  "proxy-authorization",
  "te",
  "trailer",
  "transfer-encoding",
  "upgrade",
]);

function upstreamHeaders(req: IncomingMessage, token: string, port: number): http.OutgoingHttpHeaders {
  const headers: http.OutgoingHttpHeaders = { host: `127.0.0.1:${port}` };
  for (const [name, value] of Object.entries(req.headers)) {
    if (value === undefined || HOP_BY_HOP.has(name.toLowerCase())) continue;
    headers[name] = value;
  }
  if (token) headers["x-lyci-token"] = token;
  return headers;
}

/** HTTP-прокси `/api/*` на актуальный порт backend-а. */
function apiProxy() {
  return (req: IncomingMessage, res: ServerResponse, next: () => void) => {
    const url = req.url || "";
    if (!url.startsWith("/api")) {
      next();
      return;
    }

    const { port, token } = runtime();
    const upstream = http.request(
      {
        host: "127.0.0.1",
        port,
        method: req.method,
        path: url,
        headers: upstreamHeaders(req, token, port),
      },
      (response) => {
        const headers = { ...response.headers };
        delete headers["transfer-encoding"];
        delete headers["connection"];
        res.writeHead(response.statusCode ?? 502, headers);
        response.pipe(res);
      },
    );

    upstream.on("error", (error) => {
      if (!res.headersSent) {
        res.writeHead(502, { "Content-Type": "text/plain; charset=utf-8" });
      }
      res.end(`Backend недоступен (127.0.0.1:${port}): ${error.message}`);
    });

    req.pipe(upstream);
  };
}

/**
 * WS-прокси `/ws`: сырое проксирование апгрейда на актуальный порт backend-а.
 * Токен добавляем заголовком — backend принимает `X-Lyci-Token` и для WebSocket.
 */
function attachWsProxy(server: Server): void {
  server.on("upgrade", (req, socket, head) => {
    const url = req.url || "";
    if (!url.startsWith("/ws")) return;

    const { port, token } = runtime();
    const upstream = net.connect(port, "127.0.0.1", () => {
      const lines = [`${req.method || "GET"} ${url} HTTP/1.1`];
      for (let i = 0; i < req.rawHeaders.length; i += 2) {
        const name = req.rawHeaders[i];
        if (name.toLowerCase() === "x-lyci-token") continue;
        lines.push(`${name}: ${req.rawHeaders[i + 1]}`);
      }
      if (token) lines.push(`X-Lyci-Token: ${token}`);
      lines.push("", "");
      upstream.write(lines.join("\r\n"));
      if (head?.length) upstream.write(head);
      upstream.pipe(socket);
      socket.pipe(upstream);
    });

    upstream.on("error", () => socket.destroy());
    socket.on("error", () => upstream.destroy());
  });
}

/** Один и тот же прокси для `vite dev` и `vite preview`. */
function lyciBackendProxy(): Plugin {
  return {
    name: "lyci-backend-proxy",
    configureServer(server) {
      server.middlewares.use(apiProxy());
      if (server.httpServer) attachWsProxy(server.httpServer as unknown as Server);
    },
    configurePreviewServer(server) {
      server.middlewares.use(apiProxy());
      if (server.httpServer) attachWsProxy(server.httpServer as unknown as Server);
    },
  };
}

export default defineConfig({
  plugins: [react(), lyciBackendProxy()],
  server: {
    port: 1420,
    strictPort: true,
  },
  preview: {
    port: 4173,
  },
  build: {
    outDir: "dist",
    sourcemap: false,
    chunkSizeWarningLimit: 900,
  },
});
