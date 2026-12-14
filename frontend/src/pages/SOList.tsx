import { Link, useSearchParams } from "react-router-dom";
import { api } from "../api";
import { useAuth } from "../auth";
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
    <Page title="Sales orders" back="/">
      <div className="chips" role="group" aria-label="Filter by status">
        {["", ...Object.keys(SO_STATUS_LABEL)].map((s) => (
          <button key={s} className={`chip ${s === status ? "on" : ""}`} onClick={() => setParams(s ? { status: s } : {})}>
            {s ? SO_STATUS_LABEL[s as SOStatus] : "All"}
          </button>
        ))}
      </div>
      {can("sales.write") && <Link className="primary button" to="/sales/new">+ New sales order</Link>}
      <ErrorBox error={list.error} />
      {list.loading && <p>Loading…</p>}
      {list.data?.length === 0 && <p className="muted">No sales orders here.</p>}
      <ul className="cards">
        {list.data?.map((o) => (
          <li key={o.id}><Link to={`/sales/${o.id}`} className="card">
            <b>{o.number}</b> <SOBadge status={o.status} />
            <span>{customerName(o.customer_id)}</span><span className="amount">{inr(o.total)}</span>
            {o.status === "invoiced" && <span className="muted">{inr(o.due)} still to be paid</span>}
          </Link></li>
        ))}
      </ul>
    </Page>
  );
}
