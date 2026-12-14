import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    port: 5173,
    // Backend (uvicorn) runs on :8000; proxy keeps the frontend same-origin for SSE
    proxy: { "/api": "http://localhost:8000" },
  },
  test: { environment: "node" },
});
