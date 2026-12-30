import react from "@vitejs/plugin-react";
import path from "node:path";
import { loadEnv } from "vite";
import { defineConfig } from "vitest/config";

const repo = path.resolve(__dirname, "..");

export default defineConfig(({ mode }) => {
  // Read here, on the server side only. Nothing from ../.env may reach the bundle.
  const env = { ...loadEnv(mode, repo, "CAP_"), ...process.env };
  return {
    plugins: [react()],
    resolve: { alias: { "@fixtures": path.join(repo, "fixtures/chat") } },
    server: {
      port: 5180,
      strictPort: true,
      fs: { allow: [__dirname, path.join(repo, "fixtures/chat")] },
      proxy: {
        "/api": {
          target: env.CAP_CHAT_API ?? "http://127.0.0.1:8080",
          rewrite: (url: string) => url.replace(/^\/api/, "/chat"),
          headers: { Authorization: `Bearer ${env.CAP_CHAT_TOKEN ?? ""}` },
        },
      },
    },
    test: { environment: "jsdom", globals: true },
  };
});
