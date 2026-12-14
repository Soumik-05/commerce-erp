import { useRef, useState } from "react";
import { api } from "../api";
import { inr, qty } from "../format";
import { ErrorBox, Page, msg } from "../ui";
import type { ImportReport } from "../types";

const LABEL: Record<string, string> = { Items: "Items", Partners: "Vendors & customers", Warehouses: "Warehouses", BOMs: "Bills of material", OpeningStock: "Opening stock" };

export default function Import() {
  const [file, setFile] = useState<File | null>(null);
  const [report, setReport] = useState<ImportReport | null>(null);
  const [error, setError] = useState<string | null>(null), [busy, setBusy] = useState(false);
  const input = useRef<HTMLInputElement>(null);

  const run = async (mode: "preview" | "commit") => {
    if (!file) return;
    setBusy(true); setError(null);
    try { setReport(await api.importFile(mode, file)); } catch (e) { setError(msg(e)); } finally { setBusy(false); }
  };
  const download = async () => {
    try {
      const blob = await api.importTemplate();
      const a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = "erp_import_template.xlsx"; a.click();
      URL.revokeObjectURL(a.href);
    } catch (e) { setError(msg(e)); }
  };
  const toCreate = report ? Object.values(report.sheets).reduce((n, s) => n + s.create, 0) : 0;

  return (
    <Page title="Import from Excel">
      <ol className="steps">
        <li><button onClick={download}>Download the Excel template</button> and fill in the sheets you need.</li>
        <li>Choose your file: <input ref={input} type="file" accept=".xlsx" aria-label="Excel file"
              onChange={(e) => { setFile(e.target.files?.[0] ?? null); setReport(null); setError(null); }} /></li>
        <li><button disabled={!file || busy} onClick={() => run("preview")}>Check the file</button> Nothing is saved yet.</li>
      </ol>
      <ErrorBox error={error} />

      {report && !report.committed && (
        <>
          <h2>{report.ok ? "The file looks good" : "Please fix these problems first"}</h2>
          <SheetTable report={report} />
          {report.errors.length > 0 && (
            <div className="table-wrap"><table className="errors"><thead><tr><th>Sheet</th><th>Row</th><th>Problem</th></tr></thead>
              <tbody>{report.errors.map((e, i) => <tr key={i}><td>{LABEL[e.sheet] ?? e.sheet}</td><td>{e.row || "—"}</td><td>{e.message}</td></tr>)}</tbody></table></div>
          )}
          {report.errors_truncated && <p className="muted">More problems exist than are shown. Fix these and check again.</p>}
          {report.ok && toCreate === 0 && <p className="muted">Everything in this file is already loaded. There is nothing new to import.</p>}
          {report.ok && toCreate > 0 && (
            <>
              <p>Opening stock value to be loaded: <b>{inr(report.opening_stock_value)}</b>. Compare it with your books before you continue.</p>
              <button className="primary big" disabled={busy} onClick={() => run("commit")}>{busy ? "Importing…" : "Import now"}</button>
            </>
          )}
        </>
      )}

      {report?.committed && report.reconciliation && (
        <>
          <p className="success" role="status">Import complete. All {toCreate} new record(s) were saved together.</p>
          <SheetTable report={report} />
          <h2>Reconciliation</h2>
          <p>Stock value <b>{inr(report.reconciliation.stock_value)}</b> {report.reconciliation.matches ? "matches" : "DOES NOT match"} the inventory in the books <b>{inr(report.reconciliation.gl_inventory)}</b>.</p>
          <div className="table-wrap"><table><thead><tr><th>Warehouse</th><th className="num">Items</th><th className="num">Quantity</th><th className="num">Value</th></tr></thead>
            <tbody>{report.reconciliation.by_warehouse.map((w) => <tr key={w.warehouse}><td>{w.warehouse}</td><td className="num">{w.items}</td>
              <td className="num">{qty(w.qty)}</td><td className="num">{inr(w.value)}</td></tr>)}</tbody></table></div>
        </>
      )}
    </Page>
  );
}

function SheetTable({ report }: { report: ImportReport }) {
  const rows = Object.entries(report.sheets).filter(([, s]) => s.rows > 0);
  if (rows.length === 0) return <p className="muted">The file has no rows to import.</p>;
  return (
    <div className="table-wrap"><table><thead><tr><th>Sheet</th><th>Rows</th><th>New</th><th>Already there</th></tr></thead>
      <tbody>{rows.map(([k, s]) => <tr key={k}><td>{LABEL[k] ?? k}</td><td>{s.rows}</td><td>{s.create}</td><td>{s.unchanged}</td></tr>)}</tbody></table></div>
  );
}
