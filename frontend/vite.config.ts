import react from "@vitejs/plugin-react";
import { defineConfig, loadEnv } from "vite";

export default defineConfig(({ mode }) => {
  // vite.config.ts itself runs in Node, outside the app's own
  // import.meta.env pipeline -- loadEnv() is how config code reads the
  // same .env files (see frontend/.env.example).
  const env = loadEnv(mode, process.cwd(), "VITE_");
  const allowedHosts = (env.VITE_DEV_ALLOWED_HOSTS ?? "")
    .split(",")
    .map((h) => h.trim())
    .filter(Boolean);

  return {
    plugins: [react()],
    server: {
      host: true,
      port: 5173,
      // Bind-mounted source under Docker often doesn't deliver inotify events
      // reliably across the mount boundary, so HMR falls back to polling.
      watch: {
        usePolling: true,
      },
      // Vite 5.4+ rejects requests whose Host header isn't localhost/an IP by
      // default (DNS-rebinding protection) -- which otherwise blocks this dev
      // server when reached through a reverse proxy with a real hostname.
      // Allowlist via VITE_DEV_ALLOWED_HOSTS instead of disabling the check
      // outright, or hardcoding a real domain here.
      allowedHosts,
      proxy: {
        "/api": {
          target: "http://api:8000",
          changeOrigin: true,
          rewrite: (path) => path.replace(/^\/api/, ""),
        },
      },
    },
  };
});
