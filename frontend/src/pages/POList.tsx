import { Link, useSearchParams } from "react-router-dom";
import { api } from "../api";
import { useAuth } from "../auth";
import { inr } from "../format";
import type { POCycle } from "../types";
import { CYCLE_LABEL, CycleBadge, ErrorBox, Page, useLoad } from "../ui";

/** Purchase orders, filtered by where they are in the cycle (the API's, ?cycle=); ?status= links still work. */
export default function POList() {
  const [params, setParams] = useSearchParams();
  const cycle = params.get("cycle") ?? "", status = params.get("status") ?? "";
  const { can } = useAuth();
  const list = useLoad(() => api.listPOs(status || undefined, cycle || undefined), [status, cycle]);
  const vendors = useLoad(api.vendors, []);
  const vendorName = (id: number) => vendors.data?.find((v) => v.id === id)?.name ?? `Vendor #${id}`;
  return (
    <Page title="Purchase orders">
      <div className="chips" role="group" aria-label="Filter by stage">
        {["", ...Object.keys(CYCLE_LABEL)].map((c) => (
          <button key={c} className={`chip ${c === cycle && !status ? "on" : ""}`} aria-pressed={c === cycle && !status}
                  onClick={() => setParams(c ? { cycle: c } : {})}>
            {c ? CYCLE_LABEL[c as POCycle] : "All"}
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
            <b>{p.number}</b> <CycleBadge cycle={p.cycle} />
            <span>{vendorName(p.vendor_id)}</span><span className="amount">{inr(p.total)}</span>
          </Link></li>
        ))}
      </ul>
    </Page>
  );
}
