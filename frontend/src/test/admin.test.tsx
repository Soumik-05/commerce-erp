import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import Import from "../pages/Import";
import { Items, Warehouses } from "../pages/Master";
import { ME, mockApi, renderAt, session } from "./helpers";

const sheets = (o: Record<string, [number, number, number]>) => Object.fromEntries(
  ["Items", "Partners", "Warehouses", "BOMs", "OpeningStock"].map((k) => [k, { rows: o[k]?.[0] ?? 0, create: o[k]?.[1] ?? 0, unchanged: o[k]?.[2] ?? 0 }]));
const xlsx = () => new File(["PK"], "stock.xlsx");
const pick = async () => userEvent.upload(screen.getByLabelText("Excel file"), xlsx());

describe("import screen", () => {
  it("lists every problem with its row and does not offer to import", async () => {
    mockApi({ "POST /imports/preview": { ok: false, committed: false, errors_truncated: false, opening_stock_value: "0",
      sheets: sheets({ Items: [3, 2, 0] }), errors: [{ sheet: "Items", row: 4, message: "kind must be raw or finished" }, { sheet: "OpeningStock", row: 2, message: "NOPE is not an item" }] } });
    render(<MemoryRouter><Import /></MemoryRouter>);
    await pick(); await userEvent.click(screen.getByRole("button", { name: "Check the file" }));
    expect(await screen.findByText("Please fix these problems first")).toBeInTheDocument();
    expect(screen.getByText("kind must be raw or finished")).toBeInTheDocument();
    expect(screen.getByText("NOPE is not an item")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Import now/ })).toBeNull();
  });

  it("previews, then imports, then shows the reconciliation against the books", async () => {
    const calls = mockApi({
      "POST /imports/preview": { ok: true, committed: false, errors: [], errors_truncated: false, opening_stock_value: "1200.00", sheets: sheets({ Items: [3, 3, 0], OpeningStock: [2, 2, 0] }) },
      "POST /imports/commit": { ok: true, committed: true, errors: [], errors_truncated: false, opening_stock_value: "1200.00", sheets: sheets({ Items: [3, 3, 0], OpeningStock: [2, 2, 0] }),
        reconciliation: { stock_value: "1200.00", gl_inventory: "1200.00", matches: true, by_warehouse: [{ warehouse: "MAIN", items: 2, qty: "500.0000", value: "1200.00" }] } },
    });
    render(<MemoryRouter><Import /></MemoryRouter>);
    await pick(); await userEvent.click(screen.getByRole("button", { name: "Check the file" }));
    expect(await screen.findByText("The file looks good")).toBeInTheDocument();
    expect(screen.getByText("₹ 1,200.00")).toBeInTheDocument();
    expect(calls.filter((c) => c.method === "POST")).toHaveLength(1);                 // preview only so far
    await userEvent.click(screen.getByRole("button", { name: "Import now" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Import complete");
    expect(screen.getByText(/matches/)).toBeInTheDocument();
    expect(calls.at(-1)!.url).toBe("/imports/commit");
  });

  it("says so when everything is already loaded, and gives a plain message for a bad file", async () => {
    mockApi({ "POST /imports/preview": { ok: true, committed: false, errors: [], errors_truncated: false, opening_stock_value: "0", sheets: sheets({ Items: [3, 0, 3] }) } });
    render(<MemoryRouter><Import /></MemoryRouter>);
    await pick(); await userEvent.click(screen.getByRole("button", { name: "Check the file" }));
    expect(await screen.findByText(/already loaded/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Import now/ })).toBeNull();
  });

  it("shows a friendly message when the server rejects the file", async () => {
    mockApi({ "POST /imports/preview": () => ({ status: 422, body: { error: "This file could not be read as an Excel .xlsx workbook" } }) });
    render(<MemoryRouter><Import /></MemoryRouter>);
    await pick(); await userEvent.click(screen.getByRole("button", { name: "Check the file" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("could not be opened as an Excel workbook");
  });
});

describe("master data screen", () => {
  const base = { ...session(ME.admin), "GET /items": [], "GET /partners": [], "GET /warehouses": [] };
  const items = () => renderAt("/items", { "/items": <Items /> });
  it("adds an item with exactly what was typed and refuses invalid numbers", async () => {
    const calls = mockApi({ ...base, "POST /items": { id: 9, sku: "STEEL" } });
    items();
    await userEvent.type(await screen.findByLabelText("SKU"), "STEEL");
    await userEvent.type(screen.getByLabelText("Name"), "Steel rod");
    const price = screen.getByLabelText("Sale price (₹)");
    await userEvent.clear(price); await userEvent.type(price, "10.555");
    expect(screen.getByRole("button", { name: "Add item" })).toBeDisabled();            // 3 decimals on money
    await userEvent.clear(price); await userEvent.type(price, "10.5");
    await userEvent.type(screen.getByLabelText("GST rate (%)"), "18");
    await userEvent.click(screen.getByRole("button", { name: "Add item" }));
    await screen.findByLabelText("SKU");
    const post = calls.find((c) => c.method === "POST" && c.url === "/items")!;
    expect(post.body).toEqual({ sku: "STEEL", name: "Steel rod", kind: "raw", uom: "pcs", reorder_level: "0", sale_price: "10.5",
                               gst_rate: "18", hsn_code: null });
    expect((screen.getByLabelText("SKU") as HTMLInputElement).value).toBe("");           // form cleared after success
  });

  it("explains a duplicate SKU in plain words", async () => {
    mockApi({ ...base, "POST /items": () => ({ status: 409, body: { detail: "item already exists" } }) });
    items();
    await userEvent.type(await screen.findByLabelText("SKU"), "STEEL");
    await userEvent.type(screen.getByLabelText("Name"), "Steel rod");
    await userEvent.type(screen.getByLabelText("GST rate (%)"), "18");
    await userEvent.click(screen.getByRole("button", { name: "Add item" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("An item with this SKU already exists");
  });

  it("adds a warehouse with an upper-cased code", async () => {
    const calls = mockApi({ ...base, "POST /warehouses": { id: 1 } });
    renderAt("/warehouses", { "/warehouses": <Warehouses /> });
    await userEvent.type(await screen.findByLabelText(/Code/), "main"); await userEvent.type(screen.getByLabelText("Name"), "Main godown");
    await userEvent.click(screen.getByRole("button", { name: "Add warehouse" }));
    await screen.findByLabelText(/Code/);
    expect(calls.find((c) => c.method === "POST" && c.url === "/warehouses")!.body).toEqual({ code: "MAIN", name: "Main godown" });
  });
});
