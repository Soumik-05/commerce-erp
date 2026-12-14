import { Link, useSearchParams } from "react-router-dom";
import { api } from "../api";
import { useAuth } from "../auth";
import { inr } from "../format";
import { Badge, ErrorBox, Page, STATUS_LABEL, useLoad } from "../ui";
import type { POStatus } from "../types";

export default function POList() {
  const [params, setParams] = useSearchParams();
  const status = params.get("status") ?? "";
  const { can } = useAuth();
  const list = useLoad(() => api.listPOs(status || undefined), [status]);
  const vendors = useLoad(api.vendors, []);
  const vendorName = (id: number) => vendors.data?.find((v) => v.id === id)?.name ?? `Vendor #${id}`;
  return (
    <Page title="Purchase orders" back="/">
      <div className="chips" role="group" aria-label="Filter by status">
        {["", ...Object.keys(STATUS_LABEL)].map((s) => (
          <button key={s} className={`chip ${s === status ? "on" : ""}`} onClick={() => setParams(s ? { status: s } : {})}>
            {s ? STATUS_LABEL[s as POStatus] : "All"}
          </button>
        ))}
      </div>
      {can("purchase.write") && <Link className="primary button" to="/purchase/new">+ New purchase order</Link>}
      <ErrorBox error={list.error} />
      {list.loading && <p>Loading…</p>}
      {list.data?.length === 0 && <p className="muted">No purchase orders here.</p>}
      <ul className="cards">
        {list.data?.map((p) => (
          <li key={p.id}><Link to={`/purchase/${p.id}`} className="card">
            <b>{p.number}</b> <Badge status={p.status} />
            <span>{vendorName(p.vendor_id)}</span><span className="amount">{inr(p.total)}</span>
          </Link></li>
        ))}
      </ul>
    </Page>
  );
}
