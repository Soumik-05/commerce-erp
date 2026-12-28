import type { ReactNode } from "react";
import { Link, useLocation } from "react-router-dom";
import { useAuth } from "./auth";

type Can = (perm: string) => boolean;
export interface NavItem { label: string; to: string; show: (can: Can) => boolean }
export interface NavGroup { label: string; items: NavItem[] }
const has = (perm: string) => (can: Can) => can(perm);

/** The menu (roadmap 0.2.8b), grouped as people work; each entry only for roles that may use its page. */
export const NAV: NavGroup[] = [
  { label: "Home", items: [{ label: "Home", to: "/", show: () => true }] },
  { label: "Purchasing", items: [
    { label: "Purchase orders", to: "/purchase", show: has("purchase.read") },
    { label: "Receive goods", to: "/receive", show: has("purchase.receive") },
    { label: "Supplier bills", to: "/bills", show: has("purchase.read") },
    { label: "Bills to approve", to: "/bills/held", show: has("purchase.approve") },
    { label: "Debit notes", to: "/debit-notes", show: has("purchase.read") },
    { label: "Supplier payments", to: "/supplier-payments", show: has("reports.read") },
    { label: "Goods to bill", to: "/reports/grni", show: has("reports.read") },
    { label: "Suppliers", to: "/partners?kind=vendor", show: has("purchase.read") },
  ] },
  { label: "Sales", items: [
    { label: "Sales orders", to: "/sales", show: has("sales.read") },
    { label: "Ship orders", to: "/ship", show: has("sales.write") },
    { label: "Invoices", to: "/invoices", show: has("sales.read") },
    { label: "Credit notes", to: "/credit-notes", show: has("sales.read") },
    { label: "Customer receipts", to: "/receipts", show: has("reports.read") },
    { label: "Customers", to: "/partners?kind=customer", show: has("sales.read") },
  ] },
  { label: "Production", items: [{ label: "Production orders", to: "/production", show: has("production.read") }] },
  { label: "Inventory", items: [
    { label: "Items", to: "/items", show: has("master.read") },
    { label: "Warehouses", to: "/warehouses", show: has("master.read") },
    { label: "Stock", to: "/reports/stock", show: has("inventory.read") },
  ] },
  { label: "Finance", items: [
    { label: "Reports", to: "/reports", show: has("reports.read") },
    { label: "AR aging", to: "/reports/ar-aging", show: has("reports.read") },
    { label: "Periods", to: "/periods", show: has("reports.read") },
  ] },
  { label: "Admin", items: [
    { label: "Users", to: "/users", show: has("users.write") },
    { label: "Import from Excel", to: "/import", show: has("import.write") },
    { label: "Company settings", to: "/settings", show: has("company.settings") },
  ] },
];

const split = (to: string) => { const [path, query = ""] = to.split("?"); return { path, query: new URLSearchParams(query) }; };
const under = (path: string, base: string) => (base === "/" ? path === "/" : path === base || path.startsWith(`${base}/`));

/** The menu entry a page belongs to: the longest entry path the page is at or under (an entry with a query, such as
 *  ?kind=vendor, only when the page's query has it too). Null for pages outside the menu (Security). */
export function placeOf(pathname: string, search = ""): { group: string; item: NavItem } | null {
  const params = new URLSearchParams(search);
  let best: { group: string; item: NavItem; score: number } | null = null;
  for (const g of NAV) for (const item of g.items) {
    const { path, query } = split(item.to);
    if (!under(pathname, path) || [...query].some(([k, v]) => params.get(k) !== v)) continue;
    const score = path.length * 2 + (query.size ? 1 : 0);
    if (!best || score > best.score) best = { group: g.label, item, score };
  }
  return best && { group: best.group, item: best.item };
}
/** Whether the page is the entry's own page (a list), not one under it (a detail). */
export const isEntryPage = (item: NavItem, pathname: string) => split(item.to).path === pathname;

/** The sidebar (or, on a narrow screen, the panel under the header): the groups the role may use, the current
 *  page's entry marked; account, while open as a panel (the header has no room for it there). */
export function Menu({ open, onNavigate, account }: { open: boolean; onNavigate: () => void; account?: ReactNode }) {
  const { can } = useAuth();
  const { pathname, search } = useLocation();
  const here = placeOf(pathname, search)?.item;
  return (
    <nav id="main-nav" aria-label="Main" className={`sidebar${open ? " open" : ""}`}>
      {NAV.map((g) => {
        const items = g.items.filter((i) => i.show(can));
        if (!items.length) return null;
        const id = `nav-${g.label.toLowerCase()}`;
        return (
          <div key={g.label} className="nav-group" role="group" aria-labelledby={id}>
            <span id={id} className={g.label === "Home" ? "visually-hidden" : "nav-heading"}>{g.label}</span>
            <ul>{items.map((i) => (
              <li key={i.to}><Link to={i.to} aria-current={i === here ? "page" : undefined} onClick={onNavigate}>{i.label}</Link></li>
            ))}</ul>
          </div>
        );
      })}
      {open && account}
    </nav>
  );
}
