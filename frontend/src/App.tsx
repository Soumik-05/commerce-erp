import { useEffect, useRef, useState } from "react";
import { HashRouter, Link, Navigate, Route, Routes, useLocation } from "react-router-dom";
import { AuthProvider, useAuth } from "./auth";
import { Menu } from "./nav";
import { ROLE_LABEL } from "./ui";
import ForgotPassword from "./pages/ForgotPassword";
import Home from "./pages/Home";
import Import from "./pages/Import";
import { Items, Partners, Warehouses } from "./pages/Master";
import Periods from "./pages/Periods";
import Settings from "./pages/Settings";
import Login from "./pages/Login";
import NewPO from "./pages/NewPO";
import PODetail from "./pages/PODetail";
import POList from "./pages/POList";
import { ReceiveForm, ReceiveList } from "./pages/Receive";
import ResetPassword from "./pages/ResetPassword";
import NewSO from "./pages/NewSO";
import SODetail from "./pages/SODetail";
import { InvoiceList, InvoicePrint } from "./pages/Invoices";
import { CreditNoteList, CreditNotePrint, ReturnForm } from "./pages/Returns";
import { DebitNoteList, DebitNotePrint, VendorReturnForm } from "./pages/VendorReturns";
import { NewSupplierPayment, SupplierAdvancesReport, SupplierPaymentDetail, SupplierPaymentList } from "./pages/SupplierPayments";
import { CustomerAdvances, NewReceipt, ReceiptDetail, ReceiptList } from "./pages/Receipts";
import SOList from "./pages/SOList";
import { ShipForm, ShipList } from "./pages/Ship";
import { BillList, HeldBills, NewBill } from "./pages/Bills";
import { MODetail, MOList, NewMO } from "./pages/Production";
import Security from "./pages/Security";
import Users from "./pages/Users";
import { ArAging } from "./pages/Aging";
import { Grni, Journals, Payables, Receivables } from "./pages/Ledgers";
import Reports, { ProfitAndLoss, StockValuation, TrialBalance } from "./pages/Reports";
import GstSummary from "./pages/Gst";

/** Kept only once someone hides the menu (a layout choice, nothing personal; removed when they show it again). */
const NAV_KEY = "erp.menu";

function Shell() {
  const { me, loading, signOut } = useAuth();
  const { pathname } = useLocation();
  const [menuOpen, setMenuOpen] = useState(false);
  const [collapsed, setCollapsed] = useState(() => localStorage.getItem(NAV_KEY) === "hidden");
  const menuButton = useRef<HTMLButtonElement>(null);
  useEffect(() => setMenuOpen(false), [pathname]);             // a page chosen: the narrow-screen menu closes
  useEffect(() => {
    if (!menuOpen) return;
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") { setMenuOpen(false); menuButton.current?.focus(); } };
    document.addEventListener("keydown", esc);
    return () => document.removeEventListener("keydown", esc);
  }, [menuOpen]);
  const toggleCollapsed = () => {
    const hide = !collapsed;
    setCollapsed(hide);
    try { if (hide) localStorage.setItem(NAV_KEY, "hidden"); else localStorage.removeItem(NAV_KEY); } catch { /* storage blocked */ }
  };
  if (pathname === "/reset-password") return <ResetPassword />;   // the link in the reset email, signed in or not
  if (loading) return <p className="center">Loading…</p>;
  if (!me) return (
    <Routes>
      <Route path="/forgot-password" element={<ForgotPassword />} />
      <Route path="*" element={<Login />} />
    </Routes>
  );
  return (
    <div className={`app${collapsed ? " menu-hidden" : ""}`}>
      <header className="topbar">
        <button ref={menuButton} className="menu-toggle" aria-expanded={menuOpen} aria-controls="main-nav"
                onClick={() => setMenuOpen(!menuOpen)}>Menu</button>
        <button className="collapse-toggle" aria-expanded={!collapsed} aria-controls="main-nav" onClick={toggleCollapsed}>
          {collapsed ? "Show menu" : "Hide menu"}</button>
        <Link to="/" className="brand" title="Home">{me.company}</Link>
        <span className="who">{me.email} · {ROLE_LABEL[me.role] ?? me.role}</span>
        <Link className="account" to="/security">Security</Link>
        <button className="account" onClick={signOut}>Sign out</button>
      </header>
      <div className="frame">
      <Menu open={menuOpen} onNavigate={() => setMenuOpen(false)} account={
        <div className="nav-group nav-account" role="group" aria-labelledby="nav-account">
          <span id="nav-account" className="nav-heading">Account</span>
          <p className="who">{me.email} · {ROLE_LABEL[me.role] ?? me.role}</p>
          <ul>
            <li><Link to="/security" onClick={() => setMenuOpen(false)}>Security</Link></li>
            <li><button className="link-like" onClick={signOut}>Sign out</button></li>
          </ul>
        </div>} />
      <main>
        <Routes>
          <Route path="/" element={<Home />} />
          <Route path="/receive" element={<ReceiveList />} />
          <Route path="/receive/:id" element={<ReceiveForm />} />
          <Route path="/master" element={<Navigate to="/items" replace />} />
          <Route path="/items" element={<Items />} />
          <Route path="/warehouses" element={<Warehouses />} />
          <Route path="/partners" element={<Partners />} />
          <Route path="/import" element={<Import />} />
          <Route path="/purchase" element={<POList />} />
          <Route path="/purchase/new" element={<NewPO />} />
          <Route path="/purchase/:id" element={<PODetail />} />
          <Route path="/purchase/:id/bill" element={<NewBill />} />
          <Route path="/purchase/:id/return" element={<VendorReturnForm />} />
          <Route path="/debit-notes" element={<DebitNoteList />} />
          <Route path="/debit-notes/:id" element={<DebitNotePrint />} />
          <Route path="/reports/supplier-advances" element={<SupplierAdvancesReport />} />
          <Route path="/bills" element={<BillList />} />
          <Route path="/bills/held" element={<HeldBills />} />
          <Route path="/sales" element={<SOList />} />
          <Route path="/sales/new" element={<NewSO />} />
          <Route path="/sales/:id" element={<SODetail />} />
          <Route path="/sales/:id/ship" element={<ShipForm />} />
          <Route path="/sales/:id/shipments/:shipment/return" element={<ReturnForm />} />
          <Route path="/ship" element={<ShipList />} />
          <Route path="/invoices" element={<InvoiceList />} />
          <Route path="/invoices/:id" element={<InvoicePrint />} />
          <Route path="/credit-notes" element={<CreditNoteList />} />
          <Route path="/credit-notes/:id" element={<CreditNotePrint />} />
          <Route path="/supplier-payments" element={<SupplierPaymentList />} />
          <Route path="/supplier-payments/new" element={<NewSupplierPayment />} />
          <Route path="/supplier-payments/:id" element={<SupplierPaymentDetail />} />
          <Route path="/receipts" element={<ReceiptList />} />
          <Route path="/receipts/new" element={<NewReceipt />} />
          <Route path="/receipts/:id" element={<ReceiptDetail />} />
          <Route path="/reports/customer-advances" element={<CustomerAdvances />} />
          <Route path="/reports" element={<Reports />} />
          <Route path="/reports/trial-balance" element={<TrialBalance />} />
          <Route path="/reports/profit-and-loss" element={<ProfitAndLoss />} />
          <Route path="/reports/journals" element={<Journals />} />
          <Route path="/reports/stock" element={<StockValuation />} />
          <Route path="/reports/receivables" element={<Receivables />} />
          <Route path="/reports/ar-aging" element={<ArAging />} />
          <Route path="/reports/payables" element={<Payables />} />
          <Route path="/reports/grni" element={<Grni />} />
          <Route path="/reports/gst" element={<GstSummary />} />
          <Route path="/production" element={<MOList />} />
          <Route path="/production/new" element={<NewMO />} />
          <Route path="/production/:id" element={<MODetail />} />
          <Route path="/users" element={<Users />} />
          <Route path="/periods" element={<Periods />} />
          <Route path="/settings" element={<Settings />} />
          <Route path="/security" element={<Security />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </main>
      </div>
    </div>
  );
}

export default function App() {
  return <AuthProvider><HashRouter><Shell /></HashRouter></AuthProvider>;
}
