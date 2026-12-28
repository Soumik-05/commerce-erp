import { qty as shownQty } from "./format";
import { toId } from "./ids";

/** Turns backend errors into sentences a storekeeper can act on. Never shows raw codes or stack traces. */
const KNOWN: Record<string, string> = {
  "Session ended; sign in again": "Your session has ended. Please sign in again.",
  "Receipt exceeds ordered quantity": "You can't receive more than was ordered on this line.",
  "Insufficient stock": "There isn't enough stock for this.",
  "This order's stock is not reserved": "This order's stock was never reserved, so it can't ship. Please ask an administrator to check it.",
  "Stock from this posting is reserved for sales orders": "Some of this stock is reserved for confirmed sales orders, so this can't be reversed now.",
  "You cannot approve your own PO": "You can't approve a purchase order you created. Ask another approver.",
  "Approval limit exceeded for this vendor (24h cumulative); needs an admin":
    "This vendor's approval limit for the last 24 hours would be exceeded. An admin needs to approve it.",
  "Order total is too large": "The order total is too large. Please check the quantities and prices.",
  "Goods were already received against this PO": "Goods have already been received on this order, so it can't be cancelled.",
  "Only the creator or an admin can cancel a PO": "Only the person who created this order, or an admin, can cancel it.",
  "item already exists": "An item with this SKU already exists.",
  "partner already exists": "A vendor or customer with these details already exists.",
  "warehouse already exists": "A warehouse with this code already exists.",
  "File is larger than 5 MB": "That file is bigger than 5 MB. Split it into smaller files.",
  "Please upload an Excel .xlsx file": "Please choose an Excel (.xlsx) file.",
  "This file could not be read as an Excel .xlsx workbook": "That file could not be opened as an Excel workbook. Save it as .xlsx and try again.",
  "Incorrect email or password": "Email or password is wrong. Please try again.",
  "Incorrect code": "That code isn't right. Enter the code your authenticator app shows now, or one of your backup codes.",
  "Sign-in expired; enter your password again": "Signing in took too long. Please enter your password again.",
  "Two-factor authentication required; sign in again": "Please sign in again with a code from your authenticator app.",
  "Setup expired; start again": "Setting up took too long. Please sign in again to start over.",
  "Two-factor authentication is already on": "Two-factor authentication is already set up. Please sign in again.",
  "Two-factor authentication is not available; ask an administrator":
    "Signing in with a code isn't working right now. Please ask an administrator.",
  "Too many failed attempts; try again later": "Too many failed attempts. Please wait a few minutes and try again.",
  "Temporarily unavailable; try again shortly": "This can't be done right now. Please try again in a few minutes.",
  "Too many reset requests; try again later": "Too many password reset attempts. Please wait an hour and try again.",
  "This reset link is invalid or has expired": "This link has expired or was already used. Ask for a new one below.",
  "Password reset by email is not configured; ask an administrator":
    "Password reset by email is not set up for this system. Please ask an administrator.",
  "Stock moved while the import ran; opening stock must come first. Nothing was saved":
    "Stock was received or shipped while the import was running, so nothing was saved. Opening stock must be loaded before any other movement.",
  "Another request changed the same data at the same moment; please retry":
    "Someone else changed the same stock or order at the same moment. Nothing was saved; please try again.",
  "Payment must be positive and not exceed the amount due": "The payment must be more than zero and no more than the amount due.",
  "Only invoiced orders can be paid": "An order can be paid once it has been invoiced.",
  "Shipment exceeds the quantity left to ship":
    "Someone has shipped part of this order meanwhile. Reload the page to see what is still to ship.",
  "This order has more than one shipment: reverse each one by its id":
    "This order was shipped in parts. Each shipment has to be reversed on its own.",
  "This order's stock is reserved at another warehouse":
    "This order's stock is reserved at another warehouse. Ship it from the order's own warehouse.",
  "Shipment not found": "That shipment wasn't found on this order.",
  "This shipment is already invoiced": "This shipment is already invoiced. Reload the page to see its invoice.",
  "This shipment is reversed": "This shipment was reversed, so there is nothing to invoice.",
  "This shipment is invoiced: it needs a credit note (roadmap 1.7)":
    "This shipment is invoiced, so it can't be reversed. Its goods come back with a return and a credit note.",
  "Invoice not found": "That invoice wasn't found.",
  "A GSTIN has 15 characters": "A GSTIN has 15 characters: 2 digits for the state, the 10-character PAN, then 3 more.",
  "This is not a GSTIN": "This isn't a GSTIN: 2 digits for the state, the 10-character PAN, a digit or letter, Z, and a check character.",
  "This GSTIN's state code is not valid": "This GSTIN's first two digits are not a GST state code. Check it against the registration certificate.",
  "This GSTIN's check character is wrong":
    "This GSTIN has a typing mistake: its last character does not match the rest. Check it against the registration certificate.",
  "A GST state code is needed (or a GSTIN, which names it)": "Choose the state, or enter the GSTIN (which names the state).",
  "The company's GSTIN cannot be removed": "The company's GSTIN cannot be removed. Enter the new one instead.",
  "Item not found": "That item wasn't found. It may have been removed.",
  "Partner not found": "That supplier or customer wasn't found. It may have been removed.",
  "Set the company's GSTIN in company settings first":
    "Your company's GSTIN isn't set yet, so GST can't be worked out. An administrator sets it in Company settings.",
  "A place of supply is needed: set the customer's GST state, or give place_of_supply":
    "This customer has no GST state yet. Choose the place of supply, or set the customer's state first.",
  "An unregistered supplier charges no GST": "This supplier has no GSTIN, so its bill carries no GST. Leave the GST rate at 0.",
  "Customer not found": "That customer wasn't found. It may have been removed.",
  "Warehouse not found": "That warehouse wasn't found. It may have been removed.",
  "Sales order not found": "That sales order wasn't found.",
  "Zero-price lines need an admin": "A line with a zero price needs an admin to create the order.",
  "Bill exceeds received, unbilled quantity":
    "A line asks for more than has been received and not yet billed. Reload the order to see what can still be billed.",
  "This supplier bill is already recorded":
    "This supplier's invoice number is already recorded for this supplier. Check the bills on the order.",
  "The bill date cannot be in the future": "The bill date can't be after today.",
  "as_of cannot be in the future": "The aging can't be as of a day after today.",
  "The due date cannot be before the bill date": "The due date can't be before the bill date.",
  "A supplier invoice number needs a letter or a digit": "The supplier's invoice number needs at least one letter or digit.",
  "A PO line can be billed only once per bill": "Each order line can appear only once on a bill.",
  "Bill total is too large": "The bill total is too large. Please check the quantities and prices.",
  "You cannot approve your own bill": "You can't approve a bill you entered. Ask another approver.",
  "Bill not found": "That supplier bill wasn't found.",
  "Material shortage": "There aren't enough materials in stock to make this.",
  "No BOM defined for this item": "This item has no bill of materials yet, so it can't be made. Add one first.",
  "Finished item not found": "That finished item wasn't found. Choose one from the list.",
  "Production order not found": "That production order wasn't found.",
  "A company needs at least one active admin":
    "The company must keep at least one active administrator. Make someone else an administrator first.",
  "You cannot change your own role": "You can't change your own role. Ask another administrator.",
  "You cannot deactivate yourself": "You can't deactivate your own account. Ask another administrator.",
  "Email already registered": "This email address already has an account.",
  "Email is not set up, so invitations cannot be sent; add the user with a password instead":
    "Email isn't set up on this system, so invitations can't be sent. Ask whoever runs the system to set up email.",
  "Too many invitations; try again later": "Too many invitations in the last hour. Please try again later.",
  "This user has already set a password": "This person has already chosen a password, so there is no invitation to send.",
  "This user is deactivated": "This account is deactivated.",
  "User not found": "That user wasn't found.",
  "Two-factor authentication is not set up for this user": "This person doesn't have two-factor authentication set up.",
  "You cannot reset your own two-factor authentication": "You can't reset your own two-factor authentication. Ask another administrator.",
  "Two-factor authentication is required for your role": "Your role requires two-factor authentication, so it can't be turned off.",
  "Two-factor authentication is not on": "Two-factor authentication is already off.",
  "That month has not ended yet": "That month hasn't ended yet, so it can't be closed.",
  "That month is already closed": "That month is already closed. Reload the page to see where the books stand.",
  "Pre-close checks failed": "The checks did not pass, so nothing was closed. See what failed below.",
  "Return exceeds what this receipt line received less earlier returns":
    "You can't send back more than this receipt brought in, less what has already gone back. Reload the page to see what is left.",
  "This receipt was posted before supplier bills: reverse it or correct it by hand":
    "These goods were received before supplier bills were recorded, so they can't be returned here. Reverse the receipt instead.",
  "Part of this quantity is on a held bill: approve or reject it first":
    "Part of this quantity is on a supplier bill waiting for approval. Approve or reject that bill first.",
  "This receipt is reversed": "That receipt was reversed, so nothing from it can go back. Reload the page.",
  "These receipts were received at different warehouses: name the warehouse the goods leave from":
    "These goods were received at different warehouses. Choose the warehouse they leave from.",
  "This return has a debit note: it stands":
    "This return has a debit note, so it stands. The supplier's credit note settles it; it can't be reversed.",
  // supplier payments (roadmap 1.10)
  "Allocation exceeds the bill's balance": "That is more than the bill still has open. Reload the page to see what is left.",
  "This payment is dated before a bill it pays": "The payment is dated before a bill it pays was posted. Change the date or the bills.",
  "The allocations come to more than the payment": "The amounts applied come to more than the payment.",
  "A bill is listed twice": "A bill is listed twice. Apply each bill once.",
  "This payment has nothing left to allocate": "This payment has no advance left to apply. Reload the page.",
  "The allocations come to more than the payment has left": "That is more than this payment still keeps as an advance.",
  "No open bill of this supplier is dated on or before this day":
    "This supplier has no open bill posted on or before that day, so nothing can be applied yet.",
  "This payment is reversed": "That payment was reversed, so nothing more can be done with it. Reload the page.",
  "This payment pays other documents too: reverse it as a payment":
    "This payment also pays other bills or keeps an advance. Reverse it from its own page under Supplier payments.",
  "Reverse the supplier payments first":
    "Payments are applied to this. Reverse those supplier payments (or take their allocations off) first.",
  "This receipt has returns to vendor":
    "Goods from this receipt have been sent back to the supplier, so it can't be reversed. Reverse those returns first.",
  "This bill has debit notes: it stands": "Debit notes have been raised against this bill, so it stands and can't be reversed.",
  "The supplier's credit note is already recorded": "The supplier's credit note is already recorded. Reload the page to see it.",
  "Return not found": "That return wasn't found.",
  "Debit note not found": "That debit note wasn't found.",
  "That month is not closed": "That month isn't closed, so there is nothing to reopen. Reload the page to see where the books stand.",
  // reversals in the screens (roadmap 1.11): every refusal a reversal, a cancel or a take-off can give
  "Already reversed": "This has already been reversed. Reload the page to see it.",
  "You cannot reverse your own posting": "You can't reverse something you posted yourself. Ask another accountant or an admin.",
  "Only an admin can reverse a posting whose author is not recorded":
    "Nobody is recorded as having posted this (it is older than that record), so only an admin can reverse it.",
  "Posting date cannot be in the future": "The date can't be in the future. Leave it empty to use today.",
  "This date is in a closed period":
    "That date is in a month whose books are closed. Choose a later date, or leave it empty to use today.",
  "This document already has a later posting":
    "Something on this document was posted on a later date. Choose that date or a later one, or leave it empty to use today.",
  "This item already moved at this warehouse on a later date":
    "This item has already moved at that warehouse on a later date. Choose that date or a later one, or leave it empty to use today.",
  "Stock from this posting may already have been used":
    "This stock has already been used or moved on, so it can't be taken back out. Use a return document instead.",
  "Reverse the supplier bills first": "Some of this receipt is already billed. Reverse those supplier bills first.",
  "This return has a credit note: it stands": "This return has a credit note, so it stands and can't be reversed.",
  "This receipt has refunds": "Money from this receipt was refunded to the customer, so it can't be reversed.",
  "This receipt pays other invoices too: reverse it as a receipt":
    "This receipt also pays other invoices or keeps an advance. Reverse it from its own page under Customer receipts.",
};

/** A 409 "Insufficient stock" as a sentence naming the item and how much is short; null for any other error. */
export function stockShortage(e: unknown, itemName: (id: number) => string): string | null {
  const raw = e instanceof ApiError ? (e.raw as { error?: string; detail?: { item_id?: number; required?: string; available?: string } } | null) : null;
  const d = raw?.error === "Insufficient stock" ? raw.detail : undefined;
  if (!d?.item_id || d.required === undefined || d.available === undefined) return null;
  return `Not enough ${itemName(d.item_id)} in stock: ${shownQty(d.required)} needed, ${shownQty(d.available)} available.`;
}

/** A 409 "Material shortage" as a sentence naming each material that is short; null for any other error. */
export function materialShortage(e: unknown, itemName: (id: number) => string): string | null {
  const raw = e instanceof ApiError ? (e.raw as { error?: string; detail?: { item_id?: string; required?: string; available?: string; shortage?: string }[] } | null) : null;
  if (raw?.error !== "Material shortage" || !Array.isArray(raw.detail) || raw.detail.length === 0) return null;
  const parts = raw.detail.map((d) => `${itemName(toId(d.item_id))}: ${shownQty(d.required ?? "")} needed, ${shownQty(d.available ?? "")} available (${shownQty(d.shortage ?? "")} short)`);
  return `Not enough materials to make this: ${parts.join("; ")}.`;
}

/** Messages with values in them: matched whole, rewritten with what they carry. */
const PATTERNS: [RegExp, (m: RegExpMatchArray) => string][] = [
  [/^Cannot (?:release|complete) an order in status (\w+)$/,
   (m) => `This order has already moved on: it is ${m[1]} now. Reload the page to see where it is.`],
  [/^Order is (\w+), expected (\w+)$/, (m) => `This order has already moved on: it is ${m[1]} now. Reload the page to see where it is.`],
  [/^This GSTIN is registered in state (\d+), not (\d+)$/,
   (m) => `This GSTIN is registered in state ${m[1]}, not ${m[2]}. Choose state ${m[1]}, or check the GSTIN.`],
  [/^Not a GST state code: (.+)$/, (m) => `${m[1]} is not a GST state code. Choose a state from the list.`],
  [/^Only a held bill can be (?:approved|rejected) \(this one is (\w+)\)$/,
   (m) => `This bill has already been dealt with: it is ${m[1]} now. Reload the page to see it.`],
  [/^Only a posted bill can be reversed \(this one is (\w+)\)$/,
   (m) => `This bill is ${m[1]}, so there is nothing to reverse. Reload the page to see it.`],
  [/^Cannot reverse the completion of an order in status (\w+)$/,
   (m) => `This production order is ${m[1]} now, so there is no completion to reverse. Reload the page to see it.`],
  [/^Cannot cancel an order in status (\w+)$/,
   (m) => `This order is ${m[1]} now, so it can't be cancelled. Goods already shipped come back with a return.`],
  [/^Cannot cancel a PO in status (\w+)$/, (m) => `This purchase order is ${m[1]} now, so it can't be cancelled.`],
];

export class ApiError extends Error {
  constructor(public status: number, message: string, public raw?: unknown) {
    super(message);
  }
}

export function friendlyMessage(status: number, body: unknown): string {
  const b = (body ?? {}) as { error?: string; detail?: unknown };
  const text = b.error ?? (typeof b.detail === "string" ? b.detail : undefined);
  if (text && KNOWN[text]) return KNOWN[text];
  for (const [pattern, say] of PATTERNS) { const m = text?.match(pattern); if (m) return say(m); }
  if (status === 401) return "Your session has ended. Please sign in again.";
  if (status === 403) return "You don't have permission to do this.";
  if (status === 404) return "That record wasn't found. It may have been removed.";
  if (status === 409) return text ? `This can't be done right now: ${text}.` : "This can't be done in the order's current state.";
  if (status === 413) return "That file is too large.";
  if (status === 422 || Array.isArray(b.detail)) return "Please check what you entered. Some values are missing or not valid.";
  if (status === 429) return "Too many attempts. Please wait a moment and try again.";
  if (status >= 500) return "Something went wrong on our side. Nothing was lost; please try again in a moment.";
  return "Something went wrong. Please try again.";
}
