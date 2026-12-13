// @vitest-environment node
/** Contract test: the UI's own API client against a REAL running backend. Skipped unless LIVE_API is set:
 *    LIVE_API=http://127.0.0.1:8000 npx vitest run src/test/live.test.ts   (backend with ENV=dev, ALLOW_SIGNUP=true) */
import { readFileSync } from "node:fs";
import { vi } from "vitest";
import { api, newIdempotencyKey, token } from "../api";

const BASE = process.env.LIVE_API;
// Plain Node (not jsdom): jsdom replaces File/FormData with versions Node's fetch cannot upload.
const store = new Map<string, string>();
vi.stubGlobal("sessionStorage", { getItem: (k: string) => store.get(k) ?? null, setItem: (k: string, v: string) => void store.set(k, v), removeItem: (k: string) => void store.delete(k), clear: () => store.clear() });
const live = BASE ? describe : describe.skip;

/** The code an authenticator app shows for a base32 secret at Unix time `at` (RFC 6238: HMAC-SHA1, 30 s, 6 digits). */
async function totp(secret: string, at = Date.now() / 1000): Promise<string> {
  const alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567";
  const bits = [...secret.replace(/=+$/, "")].map((c) => alphabet.indexOf(c).toString(2).padStart(5, "0")).join("");
  const key = Uint8Array.from({ length: Math.floor(bits.length / 8) }, (_, i) => parseInt(bits.slice(i * 8, i * 8 + 8), 2));
  const counter = new DataView(new ArrayBuffer(8));
  counter.setBigUint64(0, BigInt(Math.floor(at / 30)));
  const k = await crypto.subtle.importKey("raw", key, { name: "HMAC", hash: "SHA-1" }, false, ["sign"]);
  const mac = new Uint8Array(await crypto.subtle.sign("HMAC", k, counter.buffer));
  const o = mac[19] & 0xf;
  const n = ((mac[o] & 0x7f) << 24) | (mac[o + 1] << 16) | (mac[o + 2] << 8) | mac[o + 3];
  return String(n % 1_000_000).padStart(6, "0");
}

it("computes the codes an authenticator app shows (RFC 6238 test vectors)", async () => {
  const secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ";   // base32 of "12345678901234567890"
  expect(await totp(secret, 59)).toBe("287082");
  expect(await totp(secret, 1111111109)).toBe("081804");
  expect(await totp(secret, 2000000000)).toBe("279037");
});

/** A new admin's first sign-in (0.2.3): two-factor is required, so it is set up first. Returns the secret. */
async function enrol(email: string): Promise<string> {
  const step = await api.login(email, "supersecret1");
  if (step.kind !== "enrol") throw new Error(`expected the enrolment step, got ${step.kind}`);
  const { secret, otpauth_uri } = await api.enrolStart(step.ticket);
  expect(otpauth_uri).toContain(`secret=${secret}`);
  const done = await api.enrolConfirm(step.ticket, await totp(secret));
  if (done.kind !== "done") throw new Error("not signed in after the enrolment");
  expect(done.backupCodes).toHaveLength(10);
  return secret;
}

live("UI client against the live backend", () => {
  const post = async (path: string, body: unknown, auth = true) => {
    const r = await fetch(BASE + path, { method: "POST", headers: { "Content-Type": "application/json", ...(auth ? { Authorization: `Bearer ${token.get()}` } : {}) }, body: JSON.stringify(body) });
    return (await r.json()) as { id: number };
  };

  it("login -> /me -> create PO -> approve -> receive -> pay, with correct state at each step", async () => {
    const realFetch = globalThis.fetch;
    vi.stubGlobal("fetch", (u: string, i?: RequestInit) => realFetch(u.startsWith("/") ? BASE + u : u, i));
    const tag = Math.random().toString(36).slice(2, 8), email = `ui-${tag}@example.com`;
    await realFetch(`${BASE}/auth/register-tenant`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ company: `UI ${tag}`, email, password: "supersecret1" }) });
    const secret = await enrol(email);
    const me = await api.me();
    expect(me.role).toBe("admin"); expect(me.company).toBe(`UI ${tag}`);
    const again = await api.login(email, "supersecret1");                 // from now on: password, then a code
    if (again.kind !== "code") throw new Error(`expected the code step, got ${again.kind}`);
    await expect(api.loginCode(again.ticket, "000000")).rejects.toMatchObject({ status: 401, message: expect.stringMatching(/code isn't right/) });
    expect(await api.loginCode(again.ticket, await totp(secret, Date.now() / 1000 + 30))).toEqual({ kind: "done" });  // next step: not used yet

    const item = await post("/items", { sku: "STEEL", name: "Steel rod", kind: "raw" });
    const vendor = await post("/partners", { kind: "vendor", name: "SteelCo" });
    await post("/warehouses", { code: "MAIN", name: "Main" });
    expect((await api.vendors()).map((v) => v.name)).toEqual(["SteelCo"]);
    const wh = (await api.warehouses())[0];

    const po = await api.createPO(vendor.id, [{ item_id: item.id, qty: "10", unit_price: "12.50" }], newIdempotencyKey());
    expect(po.status).toBe("draft"); expect(po.total).toBe("125.00");
    expect((await api.listPOs("draft")).map((p) => p.id)).toContain(po.id);

    expect((await api.approvePO(po.id, newIdempotencyKey())).status).toBe("approved");
    const part = await api.receivePO(po.id, wh.id, [{ line_id: po.lines[0].id, qty: "4" }], newIdempotencyKey());
    expect(part.status).toBe("partially_received"); expect(part.lines[0].received_qty).toBe("4.0000");

    await expect(api.payPO(po.id, "1", newIdempotencyKey())).rejects.toMatchObject({ status: 409 });   // not billed yet
    const periods = (await (await realFetch(`${BASE}/periods`, { headers: { Authorization: `Bearer ${token.get()}` } })).json()) as { today: string };
    const billDate = periods.today;                          // the company's date (R24), never the machine's
    const bill = (await post(`/purchase-orders/${po.id}/bills`, { vendor_ref: "INV-1", bill_date: billDate,
      lines: [{ line_id: po.lines[0].id, qty: "4", unit_price: "12.50" }] })) as unknown as { status: string; value: string };
    expect([bill.status, bill.value]).toEqual(["posted", "50.00"]);      // 0.2.7: a matched bill makes it payable
    const key = newIdempotencyKey();                         // same key twice == one payment
    await api.payPO(po.id, "50", key); await api.payPO(po.id, "50", key);
    expect((await api.getPO(po.id)).paid).toBe("50.00");
    await expect(api.payPO(po.id, "0.01", newIdempotencyKey())).rejects.toMatchObject({ status: 409, message: expect.stringMatching(/no more than the amount due/) });
    await expect(api.receivePO(po.id, wh.id, [{ line_id: po.lines[0].id, qty: "7" }], newIdempotencyKey())).rejects.toMatchObject({ status: 409, message: expect.stringMatching(/more than was ordered/) });
    expect((await api.receivePO(po.id, wh.id, [{ line_id: po.lines[0].id, qty: "6" }], newIdempotencyKey())).status).toBe("received");
    expect((await api.listPOs("received")).length).toBe(1);
  });

  const XLSX = process.env.LIVE_XLSX;
  (XLSX ? it : it.skip)("uploads a real .xlsx: preview writes nothing, commit loads it and reconciles", async () => {
    const realFetch = globalThis.fetch;
    vi.stubGlobal("fetch", (u: string, i?: RequestInit) => realFetch(u.startsWith("/") ? BASE + u : u, i));
    const email = `imp-${Math.random().toString(36).slice(2, 8)}@example.com`;
    await realFetch(`${BASE}/auth/register-tenant`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ company: "Imp Co", email, password: "supersecret1" }) });
    await enrol(email);
    const file = new File([readFileSync(XLSX!)], "stock.xlsx");
    const pre = await api.importFile("preview", file);
    expect(pre.ok).toBe(true); expect(pre.sheets.Items.create).toBe(3); expect(await api.items()).toEqual([]);
    const done = await api.importFile("commit", file);
    expect(done.committed).toBe(true); expect(done.reconciliation?.matches).toBe(true); expect(done.reconciliation?.stock_value).toBe("1200.00");
    expect((await api.items()).map((i) => i.sku).sort()).toEqual(["BOLT", "STEEL", "WIDGET"]);
    const again = await api.importFile("commit", file);                      // same file again: nothing new
    expect(Object.values(again.sheets).every((s) => s.create === 0)).toBe(true);
    const blob = await api.importTemplate(); expect(blob.size).toBeGreaterThan(1000);
  });
});
