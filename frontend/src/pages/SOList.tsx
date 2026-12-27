import { Link, useSearchParams } from "react-router-dom";
import { api } from "../api";
import { useAuth } from "../auth";
import { isPositive } from "../decimal";
import { inr } from "../format";
import type { SOStatus } from "../types";
import { ErrorBox, Page, SO_STATUS_LABEL, SOBadge, useLoad } from "../ui";

export default function SOList() {
  const [params, setParams] = useSearchParams();
  const status = params.get("status") ?? "";
  const { can } = useAuth();
  const list = useLoad(() => api.listSOs(status || undefined), [status]);
  const customers = useLoad(api.customers, []);
  const customerName = (id: number) => customers.data?.find((c) => c.id === id)?.name ?? `Customer #${id}`;
  return (
    <Page title="Sales orders">
      <div className="chips" role="group" aria-label="Filter by status">
        {["", ...Object.keys(SO_STATUS_LABEL)].map((s) => (
          <button key={s} className={`chip ${s === status ? "on" : ""}`} aria-pressed={s === status} onClick={() => setParams(s ? { status: s } : {})}>
            {s ? SO_STATUS_LABEL[s as SOStatus] : "All"}
          </button>
        ))}
      </div>
      {can("sales.write") && <Link className="primary button" to="/sales/new">+ New sales order</Link>}
      <ErrorBox error={list.error} />
      {list.loading && <p>Loading…</p>}
      {list.data?.length === 0 && (status
        ? <p className="empty">No sales orders with this status. <button className="link" onClick={() => setParams({})}>Show all</button></p>
        : <p className="empty">No sales orders yet.{can("sales.write") && <> <Link to="/sales/new">Create the first one</Link>.</>}</p>)}
      {!!list.data?.length && (
        <div className="table-wrap"><table aria-label="Sales orders">
          <thead><tr><th>Order</th><th>Customer</th><th>Status</th><th className="num">Total</th><th className="num">Still to be paid</th></tr></thead>
          <tbody>{list.data.map((o) => (
            <tr key={o.id}><td><Link to={`/sales/${o.id}`}>{o.number}</Link></td><td>{customerName(o.customer_id)}</td>
              <td><SOBadge status={o.status} /></td><td className="num">{inr(o.total)}</td>
              <td className="num">{isPositive(o.payable ?? "0", 2) ? inr(o.payable ?? "0") : ""}</td></tr>
          ))}</tbody>
        </table></div>
      )}
    </Page>
  );
}
