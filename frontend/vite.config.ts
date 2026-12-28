/// <reference types="vitest/config" />
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

const API = process.env.API_URL ?? "http://127.0.0.1:8000";
const paths = ["/auth", "/me", "/company", "/users", "/items", "/partners", "/gst", "/warehouses", "/boms", "/purchase-orders",
  "/supplier-bills", "/sales-orders", "/invoices", "/credit-notes", "/debit-notes", "/vendor-returns", "/sales-returns", "/receipts", "/supplier-payments", "/customers", "/vendors", "/production-orders", "/reports", "/periods", "/imports", "/dev", "/health"];

// Served by the backend at /app (same origin as the API), so there is no CORS in production.
export default defineConfig({
  base: "/app/",
  build: { assetsInlineLimit: 0 },   // every asset a file: the API's Content-Security-Policy refuses data: URLs (R14)
  plugins: [react()],
  server: { port: 5173, proxy: Object.fromEntries(paths.map((p) => [p, API])) },
  test: { environment: "jsdom", globals: true, setupFiles: ["./src/test/setup.ts"], css: false },
});
