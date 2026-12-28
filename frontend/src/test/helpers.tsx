import { render } from "@testing-library/react";
import type { ReactElement, ReactNode } from "react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { vi } from "vitest";
import { AuthProvider, useAuth } from "../auth";

/** A route's answer: JSON body, or a file (text with its Content-Type, as the CSV download, roadmap 1.8). */
type Answer = { status?: number; body: unknown; type?: string };
type Handler = (init: RequestInit, url: string) => Answer | Promise<Answer>;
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
    const r: Answer = typeof h === "function" ? await (h as Handler)(init, url) : { body: h };
    if (r.type) return new Response(r.body as string, { status: r.status ?? 200, headers: { "Content-Type": r.type } });
    return new Response(JSON.stringify(r.body), { status: r.status ?? 200, headers: { "Content-Type": "application/json" } });
  }));
  return calls;
}

export const PO = {
  id: 7, number: "PO-00007", vendor_id: 1, status: "approved", cycle: "approved", total: "100.00", billed: "0.00", paid: "0.00", created_by: 1,
  approved_by: 2, approved_at: null,
  lines: [{ id: 11, item_id: 5, qty: "10.0000", unit_price: "10.00", received_qty: "4.0000", billed_qty: "0.0000" },
          { id: 12, item_id: 6, qty: "3.0000", unit_price: "1.00", received_qty: "0.0000", billed_qty: "0.0000" }],
};
export const ITEMS = [{ id: 5, sku: "STEEL", name: "Steel rod", kind: "raw", uom: "pcs", gst_rate: "18.00", hsn_code: "7214" },
                      { id: 6, sku: "BOLT", name: "Bolt", kind: "raw", uom: "pcs", gst_rate: "18.00", hsn_code: null }];
export const WAREHOUSES = [{ id: 3, code: "MAIN", name: "Main" }];

export const WIDGET = { id: 8, sku: "WIDGET", name: "Widget", kind: "finished", uom: "pcs", sale_price: "500.00", gst_rate: "5.00", hsn_code: "19059010" };
export const CUSTOMERS = [{ id: 2, kind: "customer", name: "BuyerCo", gstin: null, state_code: "27", b2b: false, payment_terms_days: 30 }];
export const VENDORS = [{ id: 1, kind: "vendor", name: "SteelCo", gstin: "19ABCDE1234F1ZX", state_code: "19", b2b: true, payment_terms_days: 30 }];
/** GET /gst/states (a few of them). */
export const STATES = [{ code: "19", name: "West Bengal" }, { code: "27", name: "Maharashtra" }, { code: "29", name: "Karnataka" }];
export const SO = {
  id: 9, number: "SO-00009", customer_id: 2, warehouse_id: 3, status: "draft", net_total: "1000.00", tax_total: "180.00",
  total: "1180.00", paid: "0.00", due: "1180.00",
  lines: [{ id: 21, item_id: 8, qty: "2.0000", unit_price: "500.00", shipped_qty: "0.0000", to_ship: "2.0000" }],
};
/** A shipment of SO 9 (roadmap 1.3), as GET /sales-orders/9/shipments lists it. */
export const SHIPMENT = {
  id: 30, number: "SH-2026-27-00001", so_id: 9, warehouse_id: 3, posting_date: "2026-12-16", value: "200.00",
  status: "posted", created_by: 4, lines: [{ id: 31, so_line_id: 21, item_id: 8, qty: "2.0000", value: "200.00" }],
};

/** The signed-in user of each role, with that role's permissions (app/modules/identity/service.py PERMISSIONS). */
export const ME = {
  admin: { id: 1, email: "admin@x.com", role: "admin", company: "Acme", permissions: ["*"] },
  sales: { id: 4, email: "sales@x.com", role: "sales", company: "Acme",
           permissions: ["inventory.read", "master.read", "sales.read", "sales.write"] },
  accountant: { id: 5, email: "acct@x.com", role: "accountant", company: "Acme",
                permissions: ["finance.write", "inventory.read", "master.read", "posting.reverse", "production.read",
                              "purchase.read", "reports.read", "sales.read"] },
  approver: { id: 3, email: "approver@x.com", role: "approver", company: "Acme",
              permissions: ["master.read", "purchase.approve", "purchase.read"] },
  warehouse: { id: 6, email: "stores@x.com", role: "warehouse", company: "Acme",
               permissions: ["inventory.read", "master.read", "production.read", "production.write", "purchase.read",
                             "purchase.receive"] },
};
/** The routes a signed-in page load makes: the refresh cookie gives an access token, then GET /me. */
export const session = (me: object) => ({ "POST /auth/refresh": { access_token: "t", token_type: "bearer", expires_in: 900 },
                                          "GET /me": me });
/** GET /partners answers by kind, as the API does. */
export const partners = (_init: RequestInit, url: string) => ({ body: url.includes("kind=customer") ? CUSTOMERS : VENDORS });

const SignedIn = ({ children }: { children: ReactNode }) => (useAuth().me ? <>{children}</> : <p>Loading…</p>);
/** Renders the app's screens at path, signed in (mock session() first), like the shell does once /me has loaded. */
export const renderAt = (path: string, routes: Record<string, ReactElement>) => render(
  <AuthProvider><SignedIn><MemoryRouter initialEntries={[path]}><Routes>
    {Object.entries(routes).map(([p, el]) => <Route key={p} path={p} element={el} />)}
  </Routes></MemoryRouter></SignedIn></AuthProvider>);
