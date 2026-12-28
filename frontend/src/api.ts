import { ApiError, friendlyMessage } from "./errors";
import type { Aging, CreditNote, CustomerAdvances, Receipt, ReceiptIn, ReceivablesLedger, SalesReturn } from "./types";
import type { DebitNote, GoodsReceipt, OpenDocument, ReverseBody, SupplierAdvances, SupplierPayment, SupplierPaymentIn, VendorReturn, VendorReturnIn } from "./types";
import type { Bill, BillIn, BillLineIn, BillPreview, GstSummary, CloseCheck, CompanySettings, GrniRow, ImportReport, Invoice, MfaStatus, MO, Requirement, UserRow, Item, JournalEntry, Ledger, Me, Partner, Payable, Payment, PO, Periods, ProfitAndLoss, Shipment, GstState,
  SO, StockRow, TrialBalance, Warehouse } from "./types";

/** The access token lives in memory only (R14): no script can read it from storage, and it is gone with the page.
 *  The refresh token is an httpOnly cookie the browser sends to /auth/refresh, which brings a session back. */
let access: string | null = null;
export const token = {
  get: (): string | null => access,
  set: (t: string) => { access = t; },
  clear: () => { access = null; },
};
// Earlier versions kept the token in sessionStorage: leave no copy there.
try { sessionStorage.removeItem("erp_token"); } catch { /* storage blocked */ }

const OFFLINE = "Can't reach the server. Check the connection and try again; nothing was saved twice.";
// Every call says it comes from this app: /auth/refresh and /auth/logout refuse a request without it (CSRF).
const XHR = { "X-Requested-With": "XMLHttpRequest" };
// A 401 from these is their own answer (wrong password or code, sign-in or session over), not an access token to renew.
const OWN_401 = new Set(["/auth/login", "/auth/refresh", "/auth/logout", "/auth/login/code", "/auth/login/enrol",
                         "/auth/login/enrol/confirm"]);
// Turning two-factor on or off in a session answers a wrong code with 401 too: that is the server's answer, not an
// access token to renew (renewing would send the same code again, counting a second wrong attempt, then sign out).
const CODE_CHECKS = new Set(["/auth/mfa/confirm", "/auth/mfa/disable"]);
const wrongCode = async (res: Response) =>
  ((await res.clone().json().catch(() => null)) as { detail?: unknown } | null)?.detail === "Incorrect code";

/** Where a sign-in stands after a step: signed in (with the backup codes, once, right after setting up two-factor), or
 *  the next step of a two-factor login, with its mfa_token (kept in memory by the sign-in screen only). */
export type SignIn =
  | { kind: "done"; backupCodes?: string[] }
  | { kind: "code" | "enrol"; ticket: string };
interface Granted { access_token: string; backup_codes?: string[] }
interface NextStep { mfa: "code" | "enrol"; mfa_token: string }

function signedIn(r: Granted | NextStep): SignIn {
  if ("mfa" in r) return { kind: r.mfa, ticket: r.mfa_token };
  access = r.access_token;
  return r.backup_codes ? { kind: "done", backupCodes: r.backup_codes } : { kind: "done" };
}

let refreshing: Promise<boolean> | null = null;
/** Swaps the refresh cookie for a new access token: true if the session goes on, false if it has ended. Calls made
 *  at the same time share one request, and a Web Lock queues tabs, so no tab sends a token another has just used. */
export function refreshSession(): Promise<boolean> {
  const run = async (): Promise<boolean> => {
    let res: Response;
    try {
      res = await fetch("/auth/refresh", { method: "POST", headers: XHR });
    } catch {
      throw new ApiError(0, OFFLINE);
    }
    const data = await res.json().catch(() => null);
    if (res.status === 401 || res.status === 403) { access = null; return false; }
    if (!res.ok) throw new ApiError(res.status, friendlyMessage(res.status, data), data);
    access = (data as { access_token: string }).access_token;
    return true;
  };
  if (!refreshing) {
    const locks = globalThis.navigator?.locks;
    refreshing = (locks ? locks.request("erp-refresh", run) : run()).finally(() => { refreshing = null; });
  }
  return refreshing;
}

let onUnauthorized: () => void = () => {};
export const setUnauthorizedHandler = (fn: () => void) => { onUnauthorized = fn; };

/** One key per user action, re-used on retries so a double-tap or a flaky network never posts twice. */
export const newIdempotencyKey = (): string =>
  globalThis.crypto?.randomUUID?.() ?? `k-${Date.now()}-${Math.random().toString(36).slice(2)}`;

async function send(method: string, path: string, body?: unknown, idemKey?: string, form?: URLSearchParams | FormData): Promise<Response> {
  const headers: Record<string, string> = { ...XHR };
  if (access) headers.Authorization = `Bearer ${access}`;
  if (idemKey) headers["Idempotency-Key"] = idemKey;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  try {
    return await fetch(path, { method, headers, body: form ?? (body !== undefined ? JSON.stringify(body) : undefined) });
  } catch {
    throw new ApiError(0, OFFLINE);
  }
}

async function request<T>(method: string, path: string, body?: unknown, idemKey?: string, form?: URLSearchParams | FormData): Promise<T> {
  let res = await send(method, path, body, idemKey, form);
  if (res.status === 401 && !OWN_401.has(path) && !(CODE_CHECKS.has(path) && (await wrongCode(res)))) {
    // The access token ran out: renew it once and send the same request again, with the same Idempotency-Key,
    // so a post that did reach the server is not made twice.
    if (await refreshSession()) res = await send(method, path, body, idemKey, form);
    if (res.status === 401) { access = null; onUnauthorized(); }
  }
  const type = res.headers.get("Content-Type") ?? "";
  if (res.ok && (type.includes("spreadsheetml") || type.includes("text/csv"))) return (await res.blob()) as T;
  const data = await res.json().catch(() => null);
  if (!res.ok) throw new ApiError(res.status, friendlyMessage(res.status, data), data);
  return data as T;
}

/** A query string of the values given, in order; empty ones are left out. */
const query = (q: Record<string, string | number | undefined>) =>
  new URLSearchParams(Object.entries(q).filter(([, v]) => v !== undefined && v !== "").map(([k, v]) => [k, `${v}`])).toString();
const asOf = (day?: string) => (day ? `?${query({ as_of: day })}` : "");

/** On page load: the access token was in memory, so ask the refresh cookie for a new one. null: not signed in. */
export async function restoreSession(): Promise<Me | null> {
  try {
    return (await refreshSession()) ? await api.me() : null;
  } catch {
    return null;
  }
}

export const api = {
  /** The password step. With two-factor on (or required and not set up yet) the answer is the next step. */
  login: async (email: string, password: string): Promise<SignIn> =>
    signedIn(await request<Granted | NextStep>("POST", "/auth/login", undefined, undefined,
      new URLSearchParams({ username: email, password }))),
  /** The code step: a code from the authenticator app, or a backup code. */
  loginCode: async (ticket: string, code: string): Promise<SignIn> =>
    signedIn(await request<Granted>("POST", "/auth/login/code", { mfa_token: ticket, code })),
  /** An admin or approver without two-factor: a new secret and its otpauth:// URI for the QR code. */
  enrolStart: (ticket: string) =>
    request<{ secret: string; otpauth_uri: string }>("POST", "/auth/login/enrol", { mfa_token: ticket }),
  /** Turns two-factor on with a code for that secret; signed in, with the backup codes. */
  enrolConfirm: async (ticket: string, code: string): Promise<SignIn> =>
    signedIn(await request<Granted>("POST", "/auth/login/enrol/confirm", { mfa_token: ticket, code })),
  /** Ends this device's session on the server and clears the refresh cookie; other devices stay signed in. */
  logout: () => request<null>("POST", "/auth/logout"),
  me: () => request<Me>("GET", "/me"),
  requestPasswordReset: (email: string) => request<{ detail: string }>("POST", "/auth/password-reset/request", { email }),
  confirmPasswordReset: (token: string, password: string) =>
    request<{ detail: string }>("POST", "/auth/password-reset/confirm", { token, password }),
  createItem: (b: { sku: string; name: string; kind: string; uom: string; reorder_level: string; sale_price: string;
                    gst_rate: string; hsn_code: string | null }) =>
    request<{ id: number }>("POST", "/items", b),
  /** Changes an item (roadmap 1.4: its GST rate and HSN code; documents already made keep theirs). */
  updateItem: (id: number, changes: { name?: string; gst_rate?: string; hsn_code?: string | null; sale_price?: string }) =>
    request<Item>("PATCH", `/items/${id}`, changes),
  createPartner: (b: { kind: string; name: string; gstin: string | null; state_code: string | null; address?: string }) =>
    request<{ id: number }>("POST", "/partners", b),
  updatePartner: (id: number, changes: { name?: string; gstin?: string | null; state_code?: string; address?: string | null }) =>
    request<Partner>("PATCH", `/partners/${id}`, changes),
  gstStates: () => request<GstState[]>("GET", "/gst/states"),
  createWarehouse: (b: { code: string; name: string; sellable?: boolean }) => request<{ id: number }>("POST", "/warehouses", b),
  /** Renames a warehouse or makes its stock (not) for sale (roadmap 1.7, master.write). */
  updateWarehouse: (id: number, b: { name?: string; sellable?: boolean }) => request<Warehouse>("PATCH", `/warehouses/${id}`, b),
  importTemplate: () => request<Blob>("GET", "/imports/template"),
  importFile: (mode: "preview" | "commit", file: File) => {
    const f = new FormData(); f.append("file", file);
    return request<ImportReport>("POST", `/imports/${mode}`, undefined, undefined, f);
  },
  items: () => request<Item[]>("GET", "/items"),
  vendors: () => request<Partner[]>("GET", "/partners?kind=vendor"),
  customers: () => request<Partner[]>("GET", "/partners?kind=customer"),
  warehouses: () => request<Warehouse[]>("GET", "/warehouses"),
  listPOs: (status?: string, cycle?: string) => {
    const q = query({ status, cycle });
    return request<PO[]>("GET", `/purchase-orders${q ? `?${q}` : ""}`);
  },
  getPO: (id: number) => request<PO>("GET", `/purchase-orders/${id}`),
  createPO: (vendor_id: number, lines: { item_id: number; qty: string; unit_price: string }[], key: string) =>
    request<PO>("POST", "/purchase-orders", { vendor_id, lines }, key),
  approvePO: (id: number, key: string) => request<PO>("POST", `/purchase-orders/${id}/approve`, undefined, key),
  rejectPO: (id: number, reason: string, key: string) => request<PO>("POST", `/purchase-orders/${id}/reject`, { reason }, key),
  cancelPO: (id: number, reason: string, key: string) => request<PO>("POST", `/purchase-orders/${id}/cancel`, { reason }, key),
  receivePO: (id: number, warehouse_id: number, lines: { line_id: number; qty: string }[], key: string) =>
    request<PO>("POST", `/purchase-orders/${id}/receive`, { warehouse_id, lines }, key),
  payPO: (id: number, amount: string, key: string) => request<PO>("POST", `/purchase-orders/${id}/payments`, { amount }, key),
  periods: () => request<Periods>("GET", "/periods"),
  closeCheck: (through: string) => request<CloseCheck>("GET", `/periods/close-check?${query({ through })}`),
  closePeriod: (month: string, key: string) =>
    request<{ through: string; closed_through: string }>("POST", `/periods/${encodeURIComponent(month)}/close`, undefined, key),
  reopenPeriod: (month: string, reason: string, key: string) =>
    request<{ reopened_from: string; closed_through: string | null }>("POST", `/periods/${encodeURIComponent(month)}/reopen`, { reason }, key),
  companySettings: () => request<CompanySettings>("GET", "/company/settings"),
  changeCompanySettings: (changes: Partial<CompanySettings>, key: string) =>
    request<CompanySettings>("PATCH", "/company/settings", changes, key),
  listMOs: (status?: string) => request<MO[]>("GET", `/production-orders${status ? `?${query({ status })}` : ""}`),
  getMO: (id: number) => request<MO>("GET", `/production-orders/${id}`),
  createMO: (item_id: number, warehouse_id: number, qty: string, key: string) =>
    request<MO>("POST", "/production-orders", { item_id, warehouse_id, qty }, key),
  moRequirements: (id: number) => request<Requirement[]>("GET", `/production-orders/${id}/requirements`),
  releaseMO: (id: number, key: string) => request<MO>("POST", `/production-orders/${id}/release`, undefined, key),
  completeMO: (id: number, key: string) => request<MO>("POST", `/production-orders/${id}/complete`, undefined, key),
  users: () => request<UserRow[]>("GET", "/users"),
  inviteUser: (email: string, role: string, key: string) =>
    request<UserRow & { email_sent: boolean }>("POST", "/users/invite", { email, role }, key),
  resendInvite: (id: number, key: string) => request<{ id: number; email_sent: boolean }>("POST", `/users/${id}/resend-invite`, undefined, key),
  changeRole: (id: number, role: string, key: string) =>
    request<{ id: number; email: string; role: string; active: boolean }>("PATCH", `/users/${id}`, { role }, key),
  deactivateUser: (id: number, key: string) => request<{ id: number; active: boolean }>("POST", `/users/${id}/deactivate`, undefined, key),
  resetUserMfa: (id: number, key: string) => request<{ id: number; mfa: boolean }>("POST", `/users/${id}/mfa/reset`, undefined, key),
  mfaStatus: () => request<MfaStatus>("GET", "/auth/mfa"),
  mfaSetup: () => request<{ secret: string; otpauth_uri: string }>("POST", "/auth/mfa/setup"),
  mfaConfirm: (code: string) => request<{ backup_codes: string[] }>("POST", "/auth/mfa/confirm", { code }),
  mfaDisable: (code: string) => request<null>("POST", "/auth/mfa/disable", { code }),
  logoutAll: () => request<null>("POST", "/auth/logout-all"),
  poReceipts: (id: number) => request<GoodsReceipt[]>("GET", `/purchase-orders/${id}/receipts`),
  /** Goods sent back to the supplier (roadmap 1.9): the return with its debit note, and the PO as it now stands. */
  createVendorReturn: (id: number, body: VendorReturnIn, key: string) =>
    request<VendorReturn & { po: PO }>("POST", `/purchase-orders/${id}/returns`, body, key),
  poVendorReturns: (id: number) => request<VendorReturn[]>("GET", `/purchase-orders/${id}/returns`),
  reverseVendorReturn: (id: number, ret: number, body: ReverseBody, key: string) =>
    request<PO>("POST", `/purchase-orders/${id}/returns/${ret}/reverse`, body, key),
  // reversals in the screens (roadmap 1.11): each takes { reason, posting_date? } and an Idempotency-Key
  reverseGoodsReceipt: (id: number, receipt: number, body: ReverseBody, key: string) =>
    request<unknown>("POST", `/purchase-orders/${id}/receipts/${receipt}/reverse`, body, key),
  reverseBill: (id: number, bill: number, body: ReverseBody, key: string) =>
    request<unknown>("POST", `/purchase-orders/${id}/bills/${bill}/reverse`, body, key),
  reverseSupplierPayment: (id: number, body: ReverseBody, key: string) =>
    request<SupplierPayment>("POST", `/supplier-payments/${id}/reverse`, body, key),
  takeOffSupplierAllocation: (id: number, allocation: number, body: ReverseBody, key: string) =>
    request<SupplierPayment>("POST", `/supplier-payments/${id}/allocations/${allocation}/reverse`, body, key),
  reverseReceipt: (id: number, body: ReverseBody, key: string) => request<Receipt>("POST", `/receipts/${id}/reverse`, body, key),
  takeOffReceiptAllocation: (id: number, allocation: number, body: ReverseBody, key: string) =>
    request<Receipt>("POST", `/receipts/${id}/allocations/${allocation}/reverse`, body, key),
  reverseShipment: (id: number, shipment: number, body: ReverseBody, key: string) =>
    request<unknown>("POST", `/sales-orders/${id}/shipments/${shipment}/reverse`, body, key),
  reverseCompletion: (id: number, body: ReverseBody, key: string) =>
    request<MO>("POST", `/production-orders/${id}/completion/reverse`, body, key),
  getVendorReturn: (id: number) => request<VendorReturn>("GET", `/vendor-returns/${id}`),
  listDebitNotes: () => request<DebitNote[]>("GET", `/debit-notes?${query({ limit: 200 })}`),
  getDebitNote: (id: number) => request<DebitNote>("GET", `/debit-notes/${id}`),
  /** The supplier's own credit note number for a debit note, recorded once (R31). */
  recordSupplierCredit: (id: number, ref: string, key: string) =>
    request<DebitNote>("POST", `/debit-notes/${id}/supplier-credit-note`, { ref }, key),
  supplierAdvances: () => request<SupplierAdvances>("GET", "/reports/supplier-advances"),
  // supplier payments (roadmap 1.10)
  supplierPayments: (status?: string) => request<SupplierPayment[]>("GET", `/supplier-payments?${query({ status, limit: 200 })}`),
  getSupplierPayment: (id: number) => request<SupplierPayment>("GET", `/supplier-payments/${id}`),
  createSupplierPayment: (body: SupplierPaymentIn, key: string) => request<SupplierPayment>("POST", "/supplier-payments", body, key),
  allocateSupplierPayment: (id: number, key: string) =>
    request<SupplierPayment>("POST", `/supplier-payments/${id}/allocations`, undefined, key),
  openBills: (vendor: number) => request<OpenDocument[]>("GET", `/vendors/${vendor}/open-bills`),
  poBills: (id: number) => request<Bill[]>("GET", `/purchase-orders/${id}/bills`),
  heldBills: () => request<Bill[]>("GET", `/supplier-bills?${query({ status: "held", limit: 200 })}`),
  /** Supplier bills of every PO, newest first (the latest 200), of one status or all. */
  bills: (status?: string) => request<Bill[]>("GET", `/supplier-bills?${query({ status, limit: 200 })}`),
  createBill: (po: number, body: BillIn, key: string) => request<Bill>("POST", `/purchase-orders/${po}/bills`, body, key),
  /** The bill these lines would make, with its GST; writes nothing (roadmap 1.4). */
  previewBill: (po: number, lines: BillLineIn[]) => request<BillPreview>("POST", `/purchase-orders/${po}/bills/preview`, { lines }),
  gstSummary: (from: string, to: string) => request<GstSummary>("GET", `/reports/gst?${query({ from, to })}`),
  approveBill: (po: number, bill: number, key: string) =>
    request<Bill>("POST", `/purchase-orders/${po}/bills/${bill}/approve`, undefined, key),
  rejectBill: (po: number, bill: number, reason: string, key: string) =>
    request<Bill>("POST", `/purchase-orders/${po}/bills/${bill}/reject`, { reason }, key),
  listSOs: (status?: string) => request<SO[]>("GET", `/sales-orders${status ? `?status=${status}` : ""}`),
  getSO: (id: number) => request<SO>("GET", `/sales-orders/${id}`),
  /** place_of_supply: the ship-to GST state when it is not the customer's (roadmap 1.4); left out otherwise. */
  createSO: (customer_id: number, warehouse_id: number, lines: { item_id: number; qty: string; unit_price: string }[], key: string,
             place_of_supply?: string) =>
    request<SO>("POST", "/sales-orders", { customer_id, warehouse_id, lines, ...(place_of_supply ? { place_of_supply } : {}) }, key),
  confirmSO: (id: number, key: string) => request<SO>("POST", `/sales-orders/${id}/confirm`, undefined, key),
  shipSO: (id: number, key: string) => request<SO>("POST", `/sales-orders/${id}/ship`, undefined, key),
  /** Ships these quantities of the order's lines, from its warehouse: the shipment, with the order as it now stands. */
  createShipment: (id: number, lines: { line_id: number; qty: string }[], key: string) =>
    request<Shipment & { order: SO }>("POST", `/sales-orders/${id}/shipments`, { lines }, key),
  soShipments: (id: number) => request<Shipment[]>("GET", `/sales-orders/${id}/shipments`),
  invoiceSO: (id: number, key: string) => request<SO>("POST", `/sales-orders/${id}/invoice`, undefined, key),
  /** One posted shipment's tax invoice (roadmap 1.5), with the order as it now stands. */
  invoiceShipment: (id: number, shipment: number, key: string) =>
    request<Invoice & { order: SO }>("POST", `/sales-orders/${id}/shipments/${shipment}/invoice`, undefined, key),
  soInvoices: (id: number) => request<Invoice[]>("GET", `/sales-orders/${id}/invoices`),
  listInvoices: () => request<Invoice[]>("GET", "/invoices"),
  getInvoice: (id: number) => request<Invoice>("GET", `/invoices/${id}`),
  /** Goods back from a customer against one invoiced shipment (roadmap 1.7): the return, with the order as it now stands. */
  createReturn: (id: number, shipment: number, body: { lines: { line_id: number; qty: string }[]; reason: string;
                 warehouse_id?: number; posting_date?: string }, key: string) =>
    request<SalesReturn & { order: SO }>("POST", `/sales-orders/${id}/shipments/${shipment}/returns`, body, key),
  soReturns: (id: number) => request<SalesReturn[]>("GET", `/sales-orders/${id}/returns`),
  reverseReturn: (id: number, ret: number, body: ReverseBody, key: string) =>
    request<SalesReturn>("POST", `/sales-orders/${id}/returns/${ret}/reverse`, body, key),
  /** The credit note of one return (roadmap 1.7), with the order as it now stands. */
  issueCreditNote: (id: number, ret: number, key: string) =>
    request<CreditNote & { order: SO }>("POST", `/sales-orders/${id}/returns/${ret}/credit-note`, undefined, key),
  listCreditNotes: () => request<CreditNote[]>("GET", `/credit-notes?${query({ limit: 200 })}`),
  getCreditNote: (id: number) => request<CreditNote>("GET", `/credit-notes/${id}`),
  /** A draft or confirmed order whole, or a partly shipped order's unshipped rest (roadmap 1.5). */
  cancelSO: (id: number, reason: string, key: string) => request<SO>("POST", `/sales-orders/${id}/cancel`, { reason }, key),
  paySO: (id: number, amount: string, key: string) => request<SO>("POST", `/sales-orders/${id}/payments`, { amount }, key),
  soPayments: (id: number) => request<Payment[]>("GET", `/sales-orders/${id}/payments`),
  /** Customer receipts (roadmap 1.6), newest first (the latest 200), of one status or all. */
  receipts: (status?: string) => request<Receipt[]>("GET", `/receipts?${query({ status, limit: 200 })}`),
  getReceipt: (id: number) => request<Receipt>("GET", `/receipts/${id}`),
  createReceipt: (body: ReceiptIn, key: string) => request<Receipt>("POST", "/receipts", body, key),
  /** Applies what the receipt keeps as an advance to the customer's open invoices, oldest first. */
  allocateReceipt: (id: number, key: string) => request<Receipt>("POST", `/receipts/${id}/allocations`, undefined, key),
  /** Gives back part or all of the receipt's advance (roadmap 1.7): the receipt as it now stands. */
  refundReceipt: (id: number, body: { amount: string; method: string; reference?: string; reason: string }, key: string) =>
    request<Receipt>("POST", `/receipts/${id}/refunds`, body, key),
  /** The customer's invoices not fully paid, oldest first, each with its balance. */
  openInvoices: (customer: number) => request<Invoice[]>("GET", `/customers/${customer}/open-invoices`),
  customerAdvances: () => request<CustomerAdvances>("GET", "/reports/customer-advances"),
  trialBalance: (day?: string) => request<TrialBalance>("GET", `/reports/trial-balance${asOf(day)}`),
  profitAndLoss: (day?: string) => request<ProfitAndLoss>("GET", `/reports/profit-and-loss${asOf(day)}`),
  stock: () => request<StockRow[]>("GET", "/reports/stock"),
  journals: (q: { from?: string; to?: string; ref_type?: string; limit: number; offset: number }) =>
    request<JournalEntry[]>("GET", `/reports/journals?${query(q)}`),
  receivables: () => request<ReceivablesLedger>("GET", "/reports/receivables"),
  /** AR aging (roadmap 1.8) as of a day (empty: today), of one customer or all. */
  arAging: (asOfDay?: string, customerId?: number) =>
    request<Aging>("GET", `/reports/ar-aging?${query({ as_of: asOfDay, customer_id: customerId })}`),
  /** The same as a CSV file for a spreadsheet. */
  arAgingCsv: (asOfDay?: string, customerId?: number) =>
    request<Blob>("GET", `/reports/ar-aging?${query({ as_of: asOfDay, customer_id: customerId, format: "csv" })}`),
  payables: () => request<Ledger<Payable>>("GET", "/reports/payables"),
  grni: () => request<Ledger<GrniRow>>("GET", "/reports/grni"),
};
