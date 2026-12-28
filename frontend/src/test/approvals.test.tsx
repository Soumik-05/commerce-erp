import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import type { ReactNode } from "react";
import { AuthProvider, useAuth } from "../auth";
import Home from "../pages/Home";
import PODetail from "../pages/PODetail";
import { ITEMS, mockApi, PO } from "./helpers";

// Approval needs purchase.approve (admin and the approver role); purchasers create orders but do not approve them.
const PURCHASER = { id: 2, email: "b@x.com", role: "purchaser", company: "Acme", permissions: ["inventory.read", "master.read", "purchase.read", "purchase.write"] };
const APPROVER = { id: 3, email: "a@x.com", role: "approver", company: "Acme", permissions: ["master.read", "purchase.approve", "purchase.read"] };
const DRAFT = { ...PO, status: "draft", cycle: "ordered", created_by: 1, approved_by: null };

const signedInAs = (me: object) => {
  mockApi({ "POST /auth/refresh": { access_token: "t", token_type: "bearer", expires_in: 900 }, "GET /me": me, "GET /purchase-orders/7": DRAFT, "GET /purchase-orders": [DRAFT],
            "GET /purchase-orders/7/bills": [], "GET /purchase-orders/7/returns": [], "GET /supplier-bills": [], "GET /items": ITEMS,
            "GET /partners": [{ id: 1, kind: "vendor", name: "SteelCo", gstin: null }] });
};
// Like the app shell: screens render once /me has loaded.
const SignedIn = ({ children }: { children: ReactNode }) => (useAuth().me ? <>{children}</> : <p>Loading…</p>);
const show = (path: string) => render(
  <AuthProvider><SignedIn><MemoryRouter initialEntries={[path]}><Routes>
    <Route path="/" element={<Home />} /><Route path="/purchase/:id" element={<PODetail />} />
  </Routes></MemoryRouter></SignedIn></AuthProvider>);

describe("purchase order approval", () => {
  it("offers Approve and Reject to an approver", async () => {
    signedInAs(APPROVER);
    show("/purchase/7");
    expect(await screen.findByRole("button", { name: "Approve" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Reject…" })).toBeInTheDocument();
  });

  it("does not offer them to a purchaser", async () => {
    signedInAs(PURCHASER);
    show("/purchase/7");
    expect(await screen.findByText("SteelCo")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Approve" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Reject…" })).toBeNull();
  });

  it("shows the Approvals tile only to someone who can approve", async () => {
    signedInAs(APPROVER);
    show("/");
    expect(await screen.findByText("Hello — Approvals")).toBeInTheDocument();
    expect(await screen.findByText("1 waiting for a decision")).toBeInTheDocument();
    expect(screen.queryByText("New purchase order")).toBeNull();
  });

  it("gives a purchaser the purchasing tiles without Approvals", async () => {
    signedInAs(PURCHASER);
    show("/");
    expect(await screen.findByText("New purchase order")).toBeInTheDocument();
    expect(screen.queryByText("Approvals")).toBeNull();
  });
});
