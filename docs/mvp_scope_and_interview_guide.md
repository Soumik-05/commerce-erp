# MVP scope and interview guide: Purchase → Approve → Receive

Status: DRAFT. Everything under "Assumptions" is unverified until interviews are done.
No company data belongs in this file. Interview notes are kept outside the repo.

## 1. One-page MVP scope

**Workflow:** raise purchase order (PO) → approve → receive goods → stock and ledger update.

**Why this one**
- Already built and tested in the backend (approval limits, no self-approval, audit log, append-only stock).
- Touches stores, purchase, accounts and management, so a pilot shows value quickly.
- Failure is easy to see: missing POs, wrong stock, delayed approvals.

**Assumptions to verify (do not treat as fact)**
- POs are currently raised on paper or in Excel.
- Approval is a physical signature or a phone call.
- Stores records receipts in a register, with accounts re-keying them later.
- Stock counts differ between the stores register and the books.

**In scope (pilot)**
- Vendor and item master, loaded from Excel.
- PO create, submit, approve and reject, with reason.
- Goods receipt against a PO, full receipt only at first.
- Tablet-friendly screens: stores home, purchase home, approver home.
- Plain-language errors; audit trail visible to the approver.

**Out of scope (pilot)**
- Partial receipts, returns and reversals, period close.
- CGST/SGST/IGST, e-invoicing, multi-currency.
- Sales, production and AI features.

**Success metrics (measured against the old process, in parallel)**
- PO raise-to-approve time.
- Receipts entered the same day (%).
- Stock mismatches found at the monthly count.
- Zero data-loss bugs over 2 weeks.
- Users say "I would not go back" (at least 3 of 5).

**Risks**
- Users keep the old process "just in case" → agree a cut-over date up front.
- Item master is dirty → plan an import with a reconciliation report (step 3).
- Partial deliveries are common → may force the partial receipts feature earlier.

## 2. Five-user interview guide

Format: 30–40 minutes each, at their desk, one person at a time. Ask them to **show** the actual register, sheet or form.
Do not pitch the software. Do not lead. Ask for the last real example, not "usually".

**Interviewees (confirm names and roles):** stores/godown in-charge · purchase officer · accounts clerk · production supervisor · approver (GM/owner).

### Opening, all roles (5 min)
- What is your role and what do you do on a normal day?
- Walk me through the last purchase you were involved in, start to finish.
- Which tools or sheets do you use? Can I see one?

### Stores / godown
- When goods arrive, what happens in the first 10 minutes? What do you check them against?
- Where do you record the receipt? Who else needs that information, and how does it reach them?
- Last time quantity or quality did not match the PO, what happened?
- How often are partial deliveries? How do you record them?
- How do you know current stock? When did it last disagree with the books, and why?

### Purchase officer
- How do you decide what to order, and how do you find out something is short?
- Show me the last PO: who asked for it, how it was written, who signed it, how it reached the vendor.
- How long from need to PO approved? Where does it get stuck?
- How do you handle price or rate changes, urgent orders, and orders to the same vendor repeatedly?

### Accounts
- What do you need to book a purchase? What documents arrive, and when?
- What do you re-key from other people's records? What errors have you found?
- How do you match PO, receipt and vendor bill today? What happens when they disagree?

### Production supervisor
- How do you request material? How do you find out it has arrived?
- When did a missing or late material last stop work? What was the cause?

### Approver (GM/owner)
- What do you approve, and what do you look at before signing?
- What limits do you use, informally or formally? What would you want to be told automatically?
- Last time something was approved that should not have been: what happened?

### Closing, all roles (5 min)
- If one thing in this process were fixed, what would it be?
- What would make you stop using a new system?
- Who else should I talk to? Can I see the register or sheet again later?

### After each interview (10 min)
- Write a one-paragraph summary and a list of pain points, and mark each as a fact or an opinion.
- Collect sample documents with company data removed, and store them outside the repo.
- Update the assumptions in section 1: confirmed, wrong or unknown.
