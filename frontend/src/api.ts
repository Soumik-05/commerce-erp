import { ApiError, friendlyMessage } from "./errors";
import type { ImportReport, Item, Me, Partner, PO, Warehouse } from "./types";

const KEY = "erp_token";
export const token = {
  get: (): string | null => { try { return sessionStorage.getItem(KEY); } catch { return null; } },
  set: (t: string) => { try { sessionStorage.setItem(KEY, t); } catch { /* storage blocked: stay signed in for this page only */ } },
  clear: () => { try { sessionStorage.removeItem(KEY); } catch { /* ignore */ } },
};

let onUnauthorized: () => void = () => {};
export const setUnauthorizedHandler = (fn: () => void) => { onUnauthorized = fn; };

/** One key per user action, re-used on retries so a double-tap or a flaky network never posts twice. */
export const newIdempotencyKey = (): string =>
  globalThis.crypto?.randomUUID?.() ?? `k-${Date.now()}-${Math.random().toString(36).slice(2)}`;

async function request<T>(method: string, path: string, body?: unknown, idemKey?: string, form?: URLSearchParams | FormData): Promise<T> {
  const headers: Record<string, string> = {};
  const t = token.get();
  if (t) headers.Authorization = `Bearer ${t}`;
  if (idemKey) headers["Idempotency-Key"] = idemKey;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  let res: Response;
  try {
    res = await fetch(path, { method, headers, body: form ?? (body !== undefined ? JSON.stringify(body) : undefined) });
  } catch {
    throw new ApiError(0, "Can't reach the server. Check the connection and try again; nothing was saved twice.");
  }
  if (res.ok && res.headers.get("Content-Type")?.includes("spreadsheetml")) return (await res.blob()) as T;
  const data = await res.json().catch(() => null);
  if (!res.ok) {
    if (res.status === 401 && path !== "/auth/login") { token.clear(); onUnauthorized(); }
    throw new ApiError(res.status, friendlyMessage(res.status, data), data);
  }
  return data as T;
}

export const api = {
  login: async (email: string, password: string) => {
    const r = await request<{ access_token: string }>("POST", "/auth/login", undefined, undefined,
      new URLSearchParams({ username: email, password }));
    token.set(r.access_token);
  },
  me: () => request<Me>("GET", "/me"),
  requestPasswordReset: (email: string) => request<{ detail: string }>("POST", "/auth/password-reset/request", { email }),
  confirmPasswordReset: (token: string, password: string) =>
    request<{ detail: string }>("POST", "/auth/password-reset/confirm", { token, password }),
  createItem: (b: { sku: string; name: string; kind: string; uom: string; reorder_level: string; sale_price: string }) =>
    request<{ id: number }>("POST", "/items", b),
  createPartner: (b: { kind: string; name: string; gstin: string | null }) => request<{ id: number }>("POST", "/partners", b),
  createWarehouse: (b: { code: string; name: string }) => request<{ id: number }>("POST", "/warehouses", b),
  importTemplate: () => request<Blob>("GET", "/imports/template"),
  importFile: (mode: "preview" | "commit", file: File) => {
    const f = new FormData(); f.append("file", file);
    return request<ImportReport>("POST", `/imports/${mode}`, undefined, undefined, f);
  },
  items: () => request<Item[]>("GET", "/items"),
  vendors: () => request<Partner[]>("GET", "/partners?kind=vendor"),
  customers: () => request<Partner[]>("GET", "/partners?kind=customer"),
  warehouses: () => request<Warehouse[]>("GET", "/warehouses"),
  listPOs: (status?: string) => request<PO[]>("GET", `/purchase-orders${status ? `?status=${status}` : ""}`),
  getPO: (id: number) => request<PO>("GET", `/purchase-orders/${id}`),
  createPO: (vendor_id: number, lines: { item_id: number; qty: string; unit_price: string }[], key: string) =>
    request<PO>("POST", "/purchase-orders", { vendor_id, lines }, key),
  approvePO: (id: number, key: string) => request<PO>("POST", `/purchase-orders/${id}/approve`, undefined, key),
  rejectPO: (id: number, reason: string, key: string) => request<PO>("POST", `/purchase-orders/${id}/reject`, { reason }, key),
  cancelPO: (id: number, reason: string, key: string) => request<PO>("POST", `/purchase-orders/${id}/cancel`, { reason }, key),
  receivePO: (id: number, warehouse_id: number, lines: { line_id: number; qty: string }[], key: string) =>
    request<PO>("POST", `/purchase-orders/${id}/receive`, { warehouse_id, lines }, key),
  payPO: (id: number, amount: string, key: string) => request<PO>("POST", `/purchase-orders/${id}/payments`, { amount }, key),
};
