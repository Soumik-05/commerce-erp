import { vi } from "vitest";

type Handler = (init: RequestInit, url: string) => { status?: number; body: unknown } | Promise<{ status?: number; body: unknown }>;
export interface Call { method: string; url: string; headers: Record<string, string>; body: unknown }

/** Mocks fetch by "METHOD /path" and records every call so tests can assert on what was sent. */
export function mockApi(routes: Record<string, Handler | unknown>) {
  const calls: Call[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init: RequestInit = {}) => {
    const method = init.method ?? "GET", path = url.split("?")[0];
    const h = routes[`${method} ${path}`] ?? routes[`${method} ${url}`];
    const raw = typeof init.body === "string" ? init.body : init.body?.toString();
    calls.push({ method, url, headers: (init.headers ?? {}) as Record<string, string>, body: raw && raw.startsWith("{") ? JSON.parse(raw) : raw });
    if (h === undefined) return new Response(JSON.stringify({ detail: "not mocked" }), { status: 500 });
    const r = typeof h === "function" ? await (h as Handler)(init, url) : { body: h };
    return new Response(JSON.stringify(r.body), { status: r.status ?? 200, headers: { "Content-Type": "application/json" } });
  }));
  return calls;
}

export const PO = {
  id: 7, number: "PO-00007", vendor_id: 1, status: "approved", total: "100.00", billed: "0.00", paid: "0.00", created_by: 1,
  approved_by: 2, approved_at: null,
  lines: [{ id: 11, item_id: 5, qty: "10.0000", unit_price: "10.00", received_qty: "4.0000", billed_qty: "0.0000" },
          { id: 12, item_id: 6, qty: "3.0000", unit_price: "1.00", received_qty: "0.0000", billed_qty: "0.0000" }],
};
export const ITEMS = [{ id: 5, sku: "STEEL", name: "Steel rod", kind: "raw", uom: "pcs" }, { id: 6, sku: "BOLT", name: "Bolt", kind: "raw", uom: "pcs" }];
export const WAREHOUSES = [{ id: 3, code: "MAIN", name: "Main" }];
