// @vitest-environment node
/** Contract test: the UI's own API client against a REAL running backend. Skipped unless LIVE_API is set:
 *    LIVE_API=http://127.0.0.1:8000 npx vitest run src/test/live.test.ts   (backend with ENV=dev, ALLOW_SIGNUP=true) */
import { readFileSync } from "node:fs";
import { vi } from "vitest";
import { api, newIdempotencyKey, token } from "../api";
import { addDays, addMonths, daysIn, fromIso, toIso } from "../dates";
import { sameMoney, sumMoney } from "../decimal";

const BASE = process.env.LIVE_API;
// Plain Node (not jsdom): jsdom replaces File/FormData with versions Node's fetch cannot upload.
const store = new Map<string, string>();
vi.stubGlobal("sessionStorage", { getItem: (k: string) => store.get(k) ?? null, setItem: (k: string, v: string) => void store.set(k, v), removeItem: (k: string) => void store.delete(k), clear: () => store.clear() });
const live = BASE ? describe : describe.skip;
const GSTIN = "27AAPFU0939F1ZV";   // every test company's GSTIN (roadmap 1.4: required at signup)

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
    await realFetch(`${BASE}/auth/register-tenant`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ company: `UI ${tag}`, email, password: "supersecret1", gstin: GSTIN }) });
    const secret = await enrol(email);
    const me = await api.me();
    expect(me.role).toBe("admin"); expect(me.company).toBe(`UI ${tag}`);
    const again = await api.login(email, "supersecret1");                 // from now on: password, then a code
    if (again.kind !== "code") throw new Error(`expected the code step, got ${again.kind}`);
    await expect(api.loginCode(again.ticket, "000000")).rejects.toMatchObject({ status: 401, message: expect.stringMatching(/code isn't right/) });
    expect(await api.loginCode(again.ticket, await totp(secret, Date.now() / 1000 + 30))).toEqual({ kind: "done" });  // next step: not used yet

    const item = await post("/items", { sku: "STEEL", name: "Steel rod", kind: "raw", gst_rate: "18" });
    const vendor = await post("/partners", { kind: "vendor", name: "SteelCo", state_code: "27" });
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

  it("buy -> bill -> make -> sell -> get paid through the screens' calls, and the reports reconcile", async () => {
    const realFetch = globalThis.fetch;
    vi.stubGlobal("fetch", (u: string, i?: RequestInit) => realFetch(u.startsWith("/") ? BASE + u : u, i));
    const tag = Math.random().toString(36).slice(2, 8), email = `o2c-${tag}@example.com`;
    await realFetch(`${BASE}/auth/register-tenant`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ company: `O2C ${tag}`, email, password: "supersecret1", gstin: GSTIN }) });
    await enrol(email);
    const k = newIdempotencyKey;
    const steel = await post("/items", { sku: "STEEL", name: "Steel rod", kind: "raw", gst_rate: "18" });
    const widget = await post("/items", { sku: "WIDGET", name: "Widget", kind: "finished", sale_price: "500", gst_rate: "18" });
    const vendor = await post("/partners", { kind: "vendor", name: "SteelCo", state_code: "27" });
    const customer = await post("/partners", { kind: "customer", name: "BuyerCo", state_code: "27" });
    const wh = await post("/warehouses", { code: "MAIN", name: "Main" });
    await post("/boms", { item_id: widget.id, output_qty: "1", lines: [{ component_id: steel.id, qty: "2" }] });
    const { today } = await api.periods();

    // Buy 20 steel at 10, bill it at the order price, pay the bill.
    const po = await api.createPO(vendor.id, [{ item_id: steel.id, qty: "20", unit_price: "10" }], k());
    await api.approvePO(po.id, k());
    await api.receivePO(po.id, wh.id, [{ line_id: po.lines[0].id, qty: "20" }], k());
    expect((await api.grni()).total).toBe("200.00");
    // roadmap 1.4: the preview writes nothing; SteelCo has no GSTIN, so no GST
    const preview = await api.previewBill(po.id, [{ line_id: po.lines[0].id, qty: "20", unit_price: "10" }]);
    expect([preview.value, preview.tax_total, preview.held, preview.supply, preview.lines[0].gst_rate]).toEqual(["200.00", "0.00", false, null, "0.00"]);
    expect(await api.poBills(po.id)).toEqual([]);
    const bill = await api.createBill(po.id, { vendor_ref: `INV-${tag}`, bill_date: today, lines: [{ line_id: po.lines[0].id, qty: "20", unit_price: "10" }] }, k());
    expect([bill.status, bill.value]).toEqual(["posted", "200.00"]);
    expect((await api.poBills(po.id)).map((b) => b.id)).toEqual([bill.id]);
    expect((await api.grni()).total).toBe("0.00");
    expect((await api.payables()).total).toBe("200.00");
    await api.payPO(po.id, "200", k());
    expect((await api.payables()).total).toBe("0.00");

    // Make 5 widgets from 10 steel: cost 100.
    const mo = await api.createMO(widget.id, wh.id, "5", k());
    expect([mo.status, mo.warehouse_id]).toEqual(["draft", wh.id]);
    expect(await api.moRequirements(mo.id)).toEqual([{ item_id: steel.id, required: "10.0000", on_hand: "20.0000", reserved: "0.0000", available: "20.0000", shortage: "0" }]);
    expect((await api.releaseMO(mo.id, k())).status).toBe("released");
    const made = await api.completeMO(mo.id, k());
    expect([made.status, made.cost]).toEqual(["completed", "100.00"]);
    expect((await api.listMOs("completed")).map((o) => o.id)).toEqual([mo.id]);

    // Sell 3 at 500, ship 1 and invoice it (roadmap 1.5), then the rest, invoice, get paid.
    const so = await api.createSO(customer.id, wh.id, [{ item_id: widget.id, qty: "3", unit_price: "500" }], k());
    const confirmed = await api.confirmSO(so.id, k());
    const [line] = confirmed.lines;
    expect([line.shipped_qty, line.to_ship]).toEqual(["0.0000", "3.0000"]);
    const part = await api.createShipment(so.id, [{ line_id: line.id, qty: "1" }], k());
    expect([part.status, part.warehouse_id, part.value, part.order.status]).toEqual(["posted", wh.id, "20.00", "partially_shipped"]);
    expect(part.order.lines.map((l) => [l.id, l.shipped_qty, l.to_ship])).toEqual([[line.id, "1.0000", "2.0000"]]);
    const first = await api.invoiceShipment(so.id, part.id, k());                 // 500 + 45 + 45
    expect([first.number.length, first.total, first.order.status, first.order.payable]).toEqual([16, "590.00", "partially_shipped", "590.00"]);
    expect((await api.shipSO(so.id, k())).status).toBe("shipped");                // the rest
    const shipped = await api.soShipments(so.id);
    expect(shipped.map((s) => [s.id === part.id, s.status, s.lines.map((l) => [l.so_line_id, l.qty])]))
      .toEqual([[true, "posted", [[line.id, "1.0000"]]], [false, "posted", [[line.id, "2.0000"]]]]);
    const invoiced = await api.invoiceSO(so.id, k());                              // the second shipment's invoice
    const invoices = await api.soInvoices(so.id);
    expect(invoices.map((i) => [i.total, i.lines.map((l) => l.shipment_line_id)])).toEqual([
      ["590.00", [part.lines[0].id]], ["1180.00", [shipped[1].lines[0].id]]]);
    expect((await api.soShipments(so.id)).map((s) => s.invoice_number)).toEqual(invoices.map((i) => i.number));
    const sheet = await api.getInvoice(first.id);
    expect([sheet.seller.gstin, sheet.buyer.name, sheet.place_of_supply, sheet.lines[0].gst_rate]).toEqual([GSTIN, "BuyerCo", "27", "18.00"]);
    expect((await api.listInvoices()).map((i) => i.id)).toEqual([invoices[1].id, invoices[0].id]);
    // roadmap 1.4: 3 x 500 at 18 % within Maharashtra: CGST 135 + SGST 135, frozen on the line, in the GST summary
    expect([invoiced.supply, invoiced.cgst_total, invoiced.sgst_total, invoiced.igst_total, invoiced.lines[0].gst_rate])
      .toEqual(["intra", "135.00", "135.00", "0.00", "18.00"]);
    const gst = await api.gstSummary(today, today);
    expect([gst.output.totals, gst.input.rows, gst.matches]).toEqual([{ taxable: "1500.00", cgst: "135.00", sgst: "135.00", igst: "0.00" }, [], true]);
    const due = await api.receivables();
    expect(due.lines.map((r) => [r.so_id, r.open])).toEqual([[so.id, invoiced.total]]);
    expect(due.total).toBe(invoiced.total);
    expect([invoiced.status, invoiced.payable, invoiced.ordered_total]).toEqual(["invoiced", "1770.00", "1770.00"]);
    expect((await api.paySO(so.id, first.total, k())).due).toBe("1180.00");      // the order page's payment
    // roadmap 1.6: a receipt pays the oldest open invoice, the rest is the customer's advance (2300)
    const rc = await api.createReceipt({ customer_id: customer.id, amount: "1280.00", method: "bank", reference: "UTR 1" }, k());
    expect([rc.number.length, rc.allocated, rc.unallocated, rc.allocations.map((a) => a.invoice_id)])
      .toEqual([15, "1180.00", "100.00", [invoices[1].id]]);
    expect((await api.receivables())).toMatchObject({ total: "0.00", advances: "100.00", net: "-100.00" });
    expect((await api.customerAdvances())).toMatchObject({ total: "100.00", account_balance: "100.00" });
    expect((await api.listInvoices()).map((i) => i.payment_status)).toEqual(["paid", "paid"]);
    expect((await api.openInvoices(customer.id))).toEqual([]);

    // The books: balanced; stock value equals the inventory account; profit is the sale less the cost of 3 widgets.
    const tb = await api.trialBalance();
    expect(sameMoney(tb.total_debit, tb.total_credit)).toBe(true);
    const inventory = tb.accounts.find((a) => a.code === "1200")!;
    const stock = await api.stock();
    expect(sumMoney(stock.map((r) => r.value))).toBe(inventory.balance);
    expect(inventory.balance).toBe("140.00");                                  // 10 steel at 10 + 2 widgets at 20
    expect((await api.profitAndLoss()).net_profit).toBe("1440.00");           // 1500 net sales - 60 cost of goods
    const kinds = (await api.journals({ limit: 50, offset: 0 })).map((e) => e.ref_type);
    expect(kinds).toEqual(expect.arrayContaining(["PO_RECEIPT", "SUPPLIER_BILL", "VENDOR_PAYMENT", "SO_SHIP", "INVOICE", "RECEIPT"]));   // a payment is a receipt (1.6), a supplier payment a document (1.10)

    // Cancel the unshipped rest (roadmap 1.5): 2 ordered, 1 shipped and invoiced, the other cancelled.
    const rest = await api.createSO(customer.id, wh.id, [{ item_id: widget.id, qty: "2", unit_price: "500" }], k());
    const restLine = (await api.confirmSO(rest.id, k())).lines[0];
    const one = await api.createShipment(rest.id, [{ line_id: restLine.id, qty: "1" }], k());
    expect((await api.invoiceShipment(rest.id, one.id, k())).order.status).toBe("partially_shipped");
    const cut = await api.cancelSO(rest.id, "the customer needs no more", k());
    expect([cut.status, cut.lines[0].cancelled_qty, cut.lines[0].to_ship, cut.total, cut.payable])
      .toEqual(["invoiced", "1.0000", "0.0000", "590.00", "590.00"]);
    const later = await api.allocateReceipt(rc.id, k());                          // the advance, to the new invoice
    expect([later.unallocated, (await api.getSO(rest.id)).payable, (await api.customerAdvances()).total])
      .toEqual(["0.00", "490.00", "0.00"]);

    // roadmap 1.7: the widget comes back into a quarantine not for sale, its credit note gives back the 490 open and
    // the 100 paid (back to the receipt's advance), which is then refunded.
    const quar = await post("/warehouses", { code: "QUAR", name: "Returns quarantine", sellable: false });
    expect((await api.warehouses()).find((w) => w.id === quar.id)?.sellable).toBe(false);
    const back = await api.createReturn(rest.id, one.id, { lines: [{ line_id: one.lines[0].id, qty: "1" }], reason: "crushed packets",
                                                           warehouse_id: quar.id }, k());
    expect([back.number.length, back.value, back.warehouse_id, back.order.lines[0].returned_qty]).toEqual([15, "20.00", quar.id, "1.0000"]);
    const note = await api.issueCreditNote(rest.id, back.id, k());
    expect([note.number.length, note.total, note.cgst_total, note.order.credited, note.order.payable]).toEqual([15, "590.00", "45.00", "590.00", "0.00"]);
    expect((await api.soReturns(rest.id)).map((r) => r.credit_note_number)).toEqual([note.number]);
    expect((await api.listCreditNotes()).map((n) => n.id)).toEqual([note.id]);
    expect((await api.getInvoice(note.invoice_id)).payment_status).toBe("credited");
    expect((await api.getReceipt(rc.id)).unallocated).toBe("100.00");
    const refunded = await api.refundReceipt(rc.id, { amount: "100", method: "bank", reason: "goods returned" }, k());
    expect([refunded.unallocated, refunded.refunded, refunded.refunds?.length]).toEqual(["0.00", "100.00", 1]);
    const after = await api.trialBalance();
    expect(sameMoney(after.total_debit, after.total_credit)).toBe(true);
    expect(after.accounts.find((a) => a.code === "4100")?.balance).toBe("500.00");
    expect((await api.gstSummary(today, today)).matches).toBe(true);

    // roadmap 1.8: the aging as of today equals 1100 and 2300, per customer as the receivables list says; its CSV
    // downloads as a file with the same total
    const aging = await api.arAging();
    const receivables = await api.receivables();
    expect([aging.as_of, aging.matches, aging.totals.total, aging.account_balance]).toEqual([today, true, receivables.total, receivables.account_balance]);
    expect(aging.totals.advances).toBe((await api.customerAdvances()).total);
    const file = await api.arAgingCsv();
    expect([...new Uint8Array(await file.arrayBuffer()).slice(0, 3)]).toEqual([0xef, 0xbb, 0xbf]);   // the byte order mark
    const csv = await file.text();                                                                     // decoding drops it
    expect(csv.startsWith("kind,customer,invoice,order")).toBe(true);
    expect(csv.trim().split("\r\n").at(-1)?.split(",").slice(-2)).toEqual([aging.totals.total, aging.totals.advances]);

    // roadmap 1.9: 2 of the steel go back to SteelCo; billed and paid in full, so the debit note's 20.00 is owed back
    // (no GST: SteelCo has no GSTIN), and the receipt line, the PO and the supplier advances say so
    const [receipt] = await api.poReceipts(po.id);
    const sent = await api.createVendorReturn(po.id, { lines: [{ receipt_line_id: receipt.lines[0].id, qty: "2" }], reason: "rusted rods",
                                                     warehouse_id: wh.id }, k());
    expect([sent.number.length, sent.value, sent.debit_note?.total, sent.debit_note?.ap_amount, sent.debit_note?.advance_amount,
            sent.po.lines[0].returned_qty, sent.po.debited, sent.po.advanced])
      .toEqual([15, "20.00", "20.00", "0.00", "20.00", "2.0000", "20.00", "20.00"]);     // debited: the note's total (1.10)
    expect((await api.poReceipts(po.id))[0].lines[0].returned_qty).toBe("2.0000");
    expect((await api.poVendorReturns(po.id)).map((r) => r.debit_note?.number)).toEqual([sent.debit_note?.number]);
    const dn = await api.getDebitNote(sent.debit_note!.id);
    expect([dn.return_number, dn.supplier?.name, dn.lines[0].bill_number, dn.gst_reversed]).toEqual([sent.number, "SteelCo", bill.number, true]);
    expect((await api.listDebitNotes()).map((n) => n.id)).toEqual([dn.id]);
    expect((await api.recordSupplierCredit(dn.id, "SC-CN-1", k())).supplier_credit_ref).toBe("SC-CN-1");
    expect(await api.supplierAdvances()).toMatchObject({ total: "20.00", account_balance: "20.00", matches: true });
    expect((await api.getVendorReturn(sent.id)).reason).toBe("rusted rods");
    const books = await api.trialBalance();
    expect(sameMoney(books.total_debit, books.total_credit)).toBe(true);
    expect(books.accounts.find((a) => a.code === "1500")?.balance).toBe("20.00");

    // roadmap 1.10: the PO page's payment is a payment document; the debit note took 20.00 of it back off the bill to
    // the payment's advance, which the supplier advances report lists; the bill shows its own balance
    const pv = (await api.supplierPayments()).find((p) => p.allocations.some((a) => a.po_id === po.id))!;
    expect([pv.number.slice(0, 3), pv.method, pv.amount, pv.allocated, pv.unallocated]).toEqual(["PV-", "other", "200.00", "180.00", "20.00"]);
    expect((await api.getSupplierPayment(pv.id)).allocations.map((a) => a.kind)).toEqual(["allocation", "debit_note", "allocation"]);
    expect((await api.supplierAdvances()).vendors.flatMap((v) => v.payments.map((p) => p.id))).toContain(pv.id);
    const [billNow] = await api.poBills(po.id);
    expect([billNow.paid, billNow.debited, billNow.balance, billNow.payment_status]).toEqual(["180.00", "20.00", "0.00", "paid"]);
    expect((await api.openBills(pv.vendor_id)).some((d) => d.po_id === po.id)).toBe(false);
    const pay = await api.payables();
    expect(pay.lines.find((l) => l.po_id === po.id)).toBeUndefined();
  });

  it("invites a user, changes the role, and shows the admin's own two-factor", async () => {
    const realFetch = globalThis.fetch;
    vi.stubGlobal("fetch", (u: string, i?: RequestInit) => realFetch(u.startsWith("/") ? BASE + u : u, i));
    const tag = Math.random().toString(36).slice(2, 8), email = `adm-${tag}@example.com`;
    await realFetch(`${BASE}/auth/register-tenant`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ company: `Adm ${tag}`, email, password: "supersecret1", gstin: GSTIN }) });
    await enrol(email);
    expect(await api.mfaStatus()).toEqual({ enabled: true, required: true, backup_codes_left: 10 });
    const invited = await api.inviteUser(`new-${tag}@example.com`, "sales", newIdempotencyKey());
    expect([invited.role, invited.invite_pending, invited.email_sent]).toEqual(["sales", true, true]);
    expect((await api.users()).map((u) => [u.email, u.invite_pending])).toEqual([[email, false], [`new-${tag}@example.com`, true]]);
    expect((await api.resendInvite(invited.id, newIdempotencyKey())).email_sent).toBe(true);
    expect((await api.changeRole(invited.id, "accountant", newIdempotencyKey())).role).toBe("accountant");
    const me = (await api.users()).find((u) => u.email === email)!;
    await expect(api.changeRole(me.id, "sales", newIdempotencyKey())).rejects.toMatchObject({ status: 409 });
    await expect(api.mfaDisable("000000")).rejects.toMatchObject({ status: 403 });   // required for admins
    expect(token.get()).toBeTruthy();                                                // still signed in
  });

  it("0.2.8b's calls: the PO cycle and its filter, the bills list, company settings, a month's checks, close and reopen", async () => {
    const realFetch = globalThis.fetch;
    vi.stubGlobal("fetch", (u: string, i?: RequestInit) => realFetch(u.startsWith("/") ? BASE + u : u, i));
    const tag = Math.random().toString(36).slice(2, 8), email = `polish-${tag}@example.com`;
    await realFetch(`${BASE}/auth/register-tenant`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ company: `Polish ${tag}`, email, password: "supersecret1", gstin: GSTIN }) });
    await enrol(email);
    const k = newIdempotencyKey;
    const steel = await post("/items", { sku: "STEEL", name: "Steel rod", kind: "raw", gst_rate: "18" });
    const vendor = await post("/partners", { kind: "vendor", name: "SteelCo", state_code: "27" });
    const wh = await post("/warehouses", { code: "MAIN", name: "Main" });
    const { today, closed_through } = await api.periods();
    expect(closed_through).toBeNull();

    const po = await api.createPO(vendor.id, [{ item_id: steel.id, qty: "20", unit_price: "10" }], k());
    expect(po.cycle).toBe("ordered");
    await api.approvePO(po.id, k());
    await api.receivePO(po.id, wh.id, [{ line_id: po.lines[0].id, qty: "20" }], k());
    expect((await api.getPO(po.id)).cycle).toBe("received");
    const bill = await api.createBill(po.id, { vendor_ref: `INV-${tag}`, bill_date: today, lines: [{ line_id: po.lines[0].id, qty: "20", unit_price: "10" }] }, k());
    expect((await api.listPOs(undefined, "billed")).map((p) => p.id)).toEqual([po.id]);
    await api.payPO(po.id, "200", k());
    expect((await api.listPOs(undefined, "paid")).map((p) => [p.id, p.cycle])).toEqual([[po.id, "paid"]]);
    expect(await api.listPOs("received", "ordered")).toEqual([]);
    expect((await api.bills()).map((b) => [b.number, b.po_number, b.vendor, b.status])).toEqual([[bill.number, po.number, "SteelCo", "posted"]]);
    expect(await api.bills("held")).toEqual([]);

    expect(await api.companySettings()).toMatchObject({ bill_price_tolerance_pct: "2.00", bill_price_tolerance_amount: "500.00" });
    expect((await api.changeCompanySettings({ bill_price_tolerance_pct: "3" }, k())).bill_price_tolerance_pct).toBe("3.00");
    expect((await api.companySettings()).bill_price_tolerance_pct).toBe("3.00");

    // Last month has ended and holds nothing of this company's: its checks pass; close it, then reopen it.
    const t = fromIso(today)!, last = addMonths({ ...t, d: 1 }, -1), month = toIso(last).slice(0, 7);
    const monthEnd = toIso({ ...last, d: daysIn(last.y, last.m) }), dayBefore = toIso(addDays(last, -1));
    const check = await api.closeCheck(month);
    expect([check.ok, check.as_of, check.checks.map((c) => c.check)]).toEqual([true, monthEnd,
      ["trial_balance_balances", "gl_inventory_equals_stock_valuation", "stock_ledger_reconciles_to_balances"]]);
    expect((await api.closePeriod(month, k())).closed_through).toBe(monthEnd);
    expect((await api.periods()).closed_through).toBe(monthEnd);
    await expect(api.closeCheck(toIso({ ...t, d: 1 }).slice(0, 7))).rejects.toMatchObject({ status: 409 });   // this month: not ended
    expect(await api.reopenPeriod(month, "live test: reopen", k())).toEqual({ reopened_from: month, closed_through: dayBefore });
    expect((await api.periods()).closed_through).toBe(dayBefore);                   // the books stay closed before it
  });

  const XLSX = process.env.LIVE_XLSX;
  (XLSX ? it : it.skip)("uploads a real .xlsx: preview writes nothing, commit loads it and reconciles", async () => {
    const realFetch = globalThis.fetch;
    vi.stubGlobal("fetch", (u: string, i?: RequestInit) => realFetch(u.startsWith("/") ? BASE + u : u, i));
    const email = `imp-${Math.random().toString(36).slice(2, 8)}@example.com`;
    await realFetch(`${BASE}/auth/register-tenant`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ company: "Imp Co", email, password: "supersecret1", gstin: GSTIN }) });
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
