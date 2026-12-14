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
      {list.data?.length === 0 && (cycle || status
        ? <p className="empty">No purchase orders at this stage. <button className="link" onClick={() => setParams({})}>Show all</button></p>
        : <p className="empty">No purchase orders yet.{can("purchase.write") && <> <Link to="/purchase/new">Create the first one</Link>.</>}</p>)}
      {!!list.data?.length && (
        <div className="table-wrap"><table aria-label="Purchase orders">
          <thead><tr><th>Order</th><th>Supplier</th><th>Stage</th><th className="num">Total</th><th className="num">Billed</th>
            <th className="num">Paid</th></tr></thead>
          <tbody>{list.data.map((p) => (
            <tr key={p.id}><td><Link to={`/purchase/${p.id}`}>{p.number}</Link></td><td>{vendorName(p.vendor_id)}</td>
              <td><CycleBadge cycle={p.cycle} /></td><td className="num">{inr(p.total)}</td><td className="num">{inr(p.billed)}</td>
              <td className="num">{inr(p.paid)}</td></tr>
          ))}</tbody>
        </table></div>
      )}
    </Page>
  );
}
