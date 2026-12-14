import { Link } from "react-router-dom";
import { api } from "../api";
import { useAuth } from "../auth";
import { Page, ROLE_LABEL, useLoad } from "../ui";


export default function Home() {
  const { me, can } = useAuth();
  const approvals = useLoad(() => (can("purchase.approve") ? api.listPOs("draft") : Promise.resolve([])), []);
  const toReceive = useLoad(() => (can("purchase.receive") ? api.listPOs("approved") : Promise.resolve([])), []);
  const waiting = approvals.data?.filter((p) => p.created_by !== me?.id || can("*")).length ?? 0;
  const held = useLoad(() => (can("purchase.approve") ? api.heldBills() : Promise.resolve([])), []);
  const billsWaiting = held.data?.filter((b) => b.created_by !== me?.id || can("*")).length ?? 0;
  return (
    <Page title={`Hello — ${ROLE_LABEL[me!.role] ?? me!.role}`}>
      <div className="tiles">
        {can("purchase.receive") && (
          <Link className="tile" to="/receive"><b>Receive goods</b><span>{toReceive.data ? `${toReceive.data.length} order(s) waiting` : "…"}</span></Link>
        )}
        {can("purchase.approve") && (
          <Link className="tile" to="/purchase?status=draft"><b>Approvals</b><span>{approvals.data ? `${waiting} waiting for a decision` : "…"}</span></Link>
        )}
        {can("purchase.approve") && (
          <Link className="tile" to="/bills/held"><b>Bills to approve</b><span>{held.data ? `${billsWaiting} waiting for a decision` : "…"}</span></Link>
        )}
        {can("finance.write") && can("reports.read") && (
          <Link className="tile" to="/reports/grni"><b>Goods to bill</b><span>Received from suppliers, their bill awaited</span></Link>
        )}
        {can("purchase.read") && <Link className="tile" to="/purchase"><b>Purchase orders</b><span>View and track</span></Link>}
        {can("purchase.write") && <Link className="tile" to="/purchase/new"><b>New purchase order</b><span>Order from a vendor</span></Link>}
        {can("sales.read") && <Link className="tile" to="/sales"><b>Sales orders</b><span>Confirm, ship, invoice and get paid</span></Link>}
        {can("sales.write") && <Link className="tile" to="/sales/new"><b>New sales order</b><span>Sell to a customer</span></Link>}
        {can("production.read") && <Link className="tile" to="/production"><b>Production orders</b><span>Make finished goods from materials</span></Link>}
        {can("production.write") && <Link className="tile" to="/production/new"><b>New production order</b><span>Plan what to make</span></Link>}
        {can("reports.read") && <Link className="tile" to="/reports"><b>Reports</b><span>Books, stock, receivables and payables</span></Link>}
        {!can("reports.read") && can("inventory.read") && <Link className="tile" to="/reports/stock"><b>Stock on hand</b><span>Quantity and value of each item</span></Link>}
        {can("master.write") && <Link className="tile" to="/items"><b>Items and warehouses</b><span>Add and view what you buy, make and sell</span></Link>}
        {can("users.write") && <Link className="tile" to="/users"><b>Users</b><span>Invite people, set their roles, deactivate</span></Link>}
        {can("import.write") && <Link className="tile" to="/import"><b>Import from Excel</b><span>Load items, BOMs and opening stock</span></Link>}
        {!can("purchase.read") && !can("master.write") && !can("sales.read") && <p>Your role has no screens in this version yet. Ask an administrator.</p>}
      </div>
    </Page>
  );
}
