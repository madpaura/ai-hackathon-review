import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// Sub-path the app is served under, e.g. /hackathon/. Set HRS_BASE_PATH in .env
// (compose passes it as a build arg; run.sh exports it for dev). "/" = root deploy.
const raw = process.env.HRS_BASE_PATH ?? "/";
const base = raw === "/" || raw === "" ? "/" : `/${raw.replace(/^\/+|\/+$/g, "")}/`;

export default defineConfig({
  base,
  plugins: [react(), tailwindcss()],
  server: {
    port: 5173,
    proxy: { "/api": "http://127.0.0.1:8000" },
  },
});
