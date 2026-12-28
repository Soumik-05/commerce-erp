"""Chart of accounts and the general ledger. Only this module writes journal entries.

Business dates (roadmap 0.2.5): every journal entry and stock movement carries the date it is posted on, the company's
own date (finance_settings.timezone, India by default) rather than the UTC timestamp of created_at. A posting may be
dated earlier than today, never later, and a document's postings stay in date order (inventory keeps each item's
movements at a warehouse in date order too), so the books as of any date are a real point in their history.

Period close: an admin closes the books through a month that has ended (finance_settings.closed_through, its last day;
every earlier month is closed with it) once the pre-close checks pass as of that day, and reopens a month (every later
one with it) with a reason; both are audited. No posting may be dated on or before closed_through: posting_date()
refuses it, and database triggers refuse such journal entries and stock movements whatever writes them.

Reversals (roadmap 0.2.6): a posting is undone by a new entry with its lines, debit and credit swapped (reverse_entry),
never by changing it; a reversal is itself never reversed, and no entry is reversed twice (database triggers and a
unique key check both)."""
from collections.abc import Iterable
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.orm import Session, aliased, selectinload

from app.core.audit import audit
from app.core.context import Ctx
from app.core.errors import DomainError
from app.modules.inventory import service as inventory

from .models import Account, FinanceSettings, JournalEntry, JournalLine

CHART = [("1000", "Cash", "asset"), ("1100", "Accounts Receivable", "asset"),
         ("1200", "Inventory", "asset"), ("2000", "Accounts Payable", "liability"),
         ("1401", "Input CGST", "asset"), ("1402", "Input SGST/UTGST", "asset"), ("1403", "Input IGST", "asset"),
         ("1500", "Supplier Advances", "asset"),
         ("2100", "GST Payable", "liability"), ("2101", "Output CGST", "liability"),
         ("2102", "Output SGST/UTGST", "liability"), ("2103", "Output IGST", "liability"),
         ("2200", "Goods Received Not Invoiced", "liability"),
         ("2300", "Customer Advances", "liability"),
         ("4000", "Sales", "income"), ("4100", "Sales Returns", "income"), ("5000", "Cost of Goods Sold", "expense"),
         ("5100", "Purchase Price Variance", "expense")]
CENT = Decimal("0.01")


def clock() -> datetime:
    """Now, as the books see it (tests move it to give postings other dates)."""
    return datetime.now(timezone.utc)


def open_books(db: Session, tenant_id: int):
    """A new company's chart of accounts and finance settings."""
    db.add(FinanceSettings(tenant_id=tenant_id))
    seed_accounts(db, tenant_id)


def seed_accounts(db: Session, tenant_id: int):
    for code, name, typ in CHART:
        db.add(Account(tenant_id=tenant_id, code=code, name=name, type=typ))
    db.flush()


def _settings(db: Session, tenant_id: int, lock: str | None = None) -> FinanceSettings:
    """The company's finance settings, read fresh. lock="posting": FOR KEY SHARE until the transaction ends, so a close
    waits for the postings in progress (postings do not wait for each other). lock="close": FOR UPDATE, so postings
    wait for the close or reopen and then see its closed_through."""
    q = select(FinanceSettings).where(FinanceSettings.tenant_id == tenant_id)
    if lock == "posting":
        q = q.with_for_update(read=True, key_share=True)
    elif lock == "close":
        q = q.with_for_update()
    s = db.scalar(q.execution_options(populate_existing=True))
    if s is None:
        raise RuntimeError(f"company {tenant_id} has no finance_settings row (open_books() creates it)")
    return s


def _today(s: FinanceSettings) -> date:
    return clock().astimezone(ZoneInfo(s.timezone)).date()


def today(db: Session, tenant_id: int) -> date:
    """The company's date now, in its own time zone: the business date of a posting made now."""
    return _today(_settings(db, tenant_id))


def _iso(d: date | None) -> str | None:
    return d.isoformat() if d is not None else None


def posting_date(db: Session, tenant_id: int, requested: date | None = None,
                 document: Iterable[tuple[str, int]] = ()) -> date:
    """The business date of a posting about to be made: requested, or the company's today. Refused when after the
    company's today (422), in a closed period (409), or before a posting the document already has (409). document:
    the (ref_type, ref_id) of the document's journal entries. Call it after locking the document and before locking
    stock rows (one lock order: document, finance settings, stock); post with the date it returns."""
    s = _settings(db, tenant_id, lock="posting")
    now = _today(s)
    day = requested or now
    if day > now:
        raise DomainError(422, "Posting date cannot be in the future", {"today": now.isoformat()})
    if s.closed_through is not None and day <= s.closed_through:
        raise DomainError(409, "This date is in a closed period", {"closed_through": s.closed_through.isoformat()})
    refs = [and_(JournalEntry.ref_type == t, JournalEntry.ref_id == i) for t, i in document]
    if refs:
        last = db.scalar(select(func.max(JournalEntry.entry_date)).where(JournalEntry.tenant_id == tenant_id, or_(*refs)))
        if last is not None and day < last:
            raise DomainError(409, "This document already has a later posting", {"last_posting_date": last.isoformat()})
    return day


def ensure_account(db: Session, tenant_id: int, code: str, name: str, type_: str) -> None:
    """Create the account unless this tenant already has one with that code."""
    if not db.scalar(select(Account.id).where(Account.tenant_id == tenant_id, Account.code == code)):
        db.add(Account(tenant_id=tenant_id, code=code, name=name, type=type_))
        db.flush()


def post_journal(db: Session, tenant_id: int, ref_type: str, ref_id: int, memo: str,
                 lines: list[tuple[str, Decimal, Decimal]], *, entry_date: date, user_id: int,
                 reverses_id: int | None = None):
    """lines = [(account_code, debit, credit)], dated entry_date, posted by user_id. Refuses unbalanced entries. Zero
    lines are left out, so a zero-value posting (goods at price 0, say) is an entry with no lines: the record that its
    document was posted and when (posting_date orders the document's later postings by it, a receipt points at it, a
    reversal reverses it), changing no balance (R10, kept by decision)."""
    lines = [(c, Decimal(d).quantize(CENT), Decimal(k).quantize(CENT)) for c, d, k in lines]
    if sum(d for _, d, _ in lines) != sum(k for _, _, k in lines):
        raise DomainError(500, "Unbalanced journal entry", {"ref": f"{ref_type}:{ref_id}"})
    accts = {a.code: a.id for a in db.scalars(select(Account).where(Account.tenant_id == tenant_id))}
    entry = JournalEntry(tenant_id=tenant_id, ref_type=ref_type, ref_id=ref_id, memo=memo, entry_date=entry_date,
                         user_id=user_id, reverses_id=reverses_id)
    for code, d, k in lines:
        if d or k:
            entry.lines.append(JournalLine(account_id=accts[code], debit=d, credit=k))
    db.add(entry)
    db.flush()
    return entry


def _reversed():
    """Condition: the JournalEntry in the query has been reversed."""
    rev = aliased(JournalEntry)
    return exists().where(rev.reverses_id == JournalEntry.id)


def postings(db: Session, tenant_id: int, ref_type: str, ref_id: int) -> list[dict]:
    """A document's journal entries of one kind, oldest first, without reversals: each one's id, posting_date, amount
    (its debits), user_id (who posted it; None before 0.2.6) and whether it has been reversed."""
    amount = (select(func.coalesce(func.sum(JournalLine.debit), 0)).where(
        JournalLine.tenant_id == JournalEntry.tenant_id, JournalLine.entry_id == JournalEntry.id).scalar_subquery())
    q = (select(JournalEntry.id, JournalEntry.entry_date, amount, JournalEntry.user_id, _reversed())
         .where(JournalEntry.tenant_id == tenant_id, JournalEntry.ref_type == ref_type, JournalEntry.ref_id == ref_id,
                JournalEntry.reverses_id.is_(None)).order_by(JournalEntry.id))
    return [{"id": i, "posting_date": d, "amount": Decimal(str(a)), "user_id": u, "reversed": bool(r)}
            for i, d, a, u, r in db.execute(q)]


def reverse_entry(db: Session, ctx: Ctx, entry_id: int, memo: str, *, entry_date: date) -> JournalEntry:
    """Posts the reversal of one of the company's journal entries: its lines with debit and credit swapped, for the
    same document, dated entry_date (from posting_date(), so never before the entry) and posted by ctx's user. 409
    "Already reversed" if it has been. The caller holds its document's lock, so no other reversal of it can land
    meanwhile; the database refuses a second one anyway."""
    entry = db.scalar(select(JournalEntry).where(JournalEntry.tenant_id == ctx.tenant_id, JournalEntry.id == entry_id)
                      .execution_options(populate_existing=True))
    if entry is None or entry.reverses_id is not None:
        raise RuntimeError(f"journal entry {entry_id} is not a posting of company {ctx.tenant_id}")
    if db.scalar(select(_reversed()).where(JournalEntry.id == entry_id)):
        raise DomainError(409, "Already reversed")
    codes = {a.id: a.code for a in db.scalars(select(Account).where(Account.tenant_id == ctx.tenant_id))}
    return post_journal(db, ctx.tenant_id, entry.ref_type, entry.ref_id, memo,
                        [(codes[ln.account_id], ln.credit, ln.debit) for ln in entry.lines],
                        entry_date=entry_date, user_id=ctx.user_id, reverses_id=entry.id)


def trial_balance(db: Session, tenant_id: int, as_of: date | None = None):
    """Every account's debits, credits and balance, from the entries dated on or before as_of (all of them without)."""
    lines = select(JournalLine.account_id, JournalLine.debit, JournalLine.credit).where(JournalLine.tenant_id == tenant_id)
    if as_of is not None:
        lines = lines.join(JournalEntry, (JournalEntry.tenant_id == JournalLine.tenant_id)
                           & (JournalEntry.id == JournalLine.entry_id)).where(JournalEntry.entry_date <= as_of)
    lines = lines.subquery()
    rows = db.execute(
        select(Account.code, Account.name, Account.type,
               func.coalesce(func.sum(lines.c.debit), 0),
               func.coalesce(func.sum(lines.c.credit), 0))
        .select_from(Account)
        .outerjoin(lines, lines.c.account_id == Account.id)
        .where(Account.tenant_id == tenant_id)
        .group_by(Account.id).order_by(Account.code)).all()
    return [{"code": c, "name": n, "type": t, "debit": d, "credit": k, "balance": d - k}
            for c, n, t, d, k in rows]


def account_balance(db: Session, tenant_id: int, code: str, as_of: date | None = None) -> Decimal:
    """One account's balance, debits less credits, over every entry (0 for an account with none); as_of: only the
    entries dated on or before it, as the trial balance (AR aging, roadmap 1.8)."""
    q = (select(func.coalesce(func.sum(JournalLine.debit), 0), func.coalesce(func.sum(JournalLine.credit), 0))
         .join(Account, and_(Account.tenant_id == JournalLine.tenant_id, Account.id == JournalLine.account_id))
         .where(JournalLine.tenant_id == tenant_id, Account.code == code))
    if as_of is not None:
        q = q.join(JournalEntry, and_(JournalEntry.tenant_id == JournalLine.tenant_id,
                                      JournalEntry.id == JournalLine.entry_id)).where(JournalEntry.entry_date <= as_of)
    total = db.execute(q).one()
    return (Decimal(str(total[0])) - Decimal(str(total[1]))).quantize(CENT) + 0


def reversal_dates(db: Session, tenant_id: int, entry_ids: Iterable[int]) -> dict[int, date]:
    """{entry id: the date of the entry that reverses it}, for those of entry_ids that are reversed."""
    ids = sorted(set(entry_ids))
    if not ids:
        return {}
    return dict(db.execute(select(JournalEntry.reverses_id, JournalEntry.entry_date).where(
        JournalEntry.tenant_id == tenant_id, JournalEntry.reverses_id.in_(ids))).all())


def first_posting_dates(db: Session, tenant_id: int, ref_type: str, ref_ids: Iterable[int]) -> dict[int, date]:
    """{document id: the date of its first posting of ref_type still standing} (not a reversal, not reversed)."""
    ids = sorted(set(ref_ids))
    if not ids:
        return {}
    return dict(db.execute(
        select(JournalEntry.ref_id, func.min(JournalEntry.entry_date))
        .where(JournalEntry.tenant_id == tenant_id, JournalEntry.ref_type == ref_type, JournalEntry.ref_id.in_(ids),
               JournalEntry.reverses_id.is_(None), ~_reversed())
        .group_by(JournalEntry.ref_id)).all())


def journals(db: Session, tenant_id: int, start: date | None = None, end: date | None = None,
             ref_type: str | None = None, limit: int = 50, offset: int = 0) -> list[dict]:
    """The company's journal entries dated start to end (both included; either open), of one kind or all, newest first
    (by date, then latest posted): each with its lines (account code and name, debit, credit, in posting order), the
    email of who posted it (None before 0.2.6), the entry it reverses and the entry that reverses it."""
    if start and end and start > end:
        raise DomainError(422, "The start date is after the end date")
    # identity imports finance (a new company's books), so finance looks it up when it runs, not when it loads
    from app.modules.identity import service as identity
    q = select(JournalEntry).where(JournalEntry.tenant_id == tenant_id)
    if start:
        q = q.where(JournalEntry.entry_date >= start)
    if end:
        q = q.where(JournalEntry.entry_date <= end)
    if ref_type:
        q = q.where(JournalEntry.ref_type == ref_type)
    entries = db.scalars(q.options(selectinload(JournalEntry.lines))
                         .order_by(JournalEntry.entry_date.desc(), JournalEntry.id.desc()).limit(limit).offset(offset)).all()
    ids = [e.id for e in entries]
    reversed_by = dict(db.execute(select(JournalEntry.reverses_id, JournalEntry.id).where(
        JournalEntry.tenant_id == tenant_id, JournalEntry.reverses_id.in_(ids))).all()) if ids else {}
    accounts = {a.id: a for a in db.scalars(select(Account).where(Account.tenant_id == tenant_id))}
    emails = identity.user_emails(db, tenant_id, [e.user_id for e in entries if e.user_id is not None])
    return [{"id": e.id, "posting_date": e.entry_date, "ref_type": e.ref_type, "ref_id": e.ref_id, "memo": e.memo,
             "posted_by": emails.get(e.user_id), "reverses_id": e.reverses_id, "reversed_by_id": reversed_by.get(e.id),
             "lines": [{"account": accounts[ln.account_id].code, "name": accounts[ln.account_id].name,
                        "debit": ln.debit, "credit": ln.credit} for ln in sorted(e.lines, key=lambda ln: ln.id)]}
            for e in entries]


def entries_between(db: Session, tenant_id: int, ref_types: Iterable[str], start: date, end: date) -> list[dict]:
    """The journal entries of these kinds dated start to end (both included), oldest first: id, ref_type, ref_id,
    reverses_id and posting_date (the GST summary, roadmap 1.4)."""
    rows = db.execute(select(JournalEntry.id, JournalEntry.ref_type, JournalEntry.ref_id, JournalEntry.reverses_id,
                             JournalEntry.entry_date)
                      .where(JournalEntry.tenant_id == tenant_id, JournalEntry.ref_type.in_(list(ref_types)),
                             JournalEntry.entry_date >= start, JournalEntry.entry_date <= end)
                      .order_by(JournalEntry.entry_date, JournalEntry.id)).all()
    return [{"id": i, "ref_type": t, "ref_id": r, "reverses_id": rv, "posting_date": d} for i, t, r, rv, d in rows]


def account_movements(db: Session, tenant_id: int, codes: Iterable[str], start: date, end: date) -> dict[str, Decimal]:
    """{code: debits less credits} of these accounts over the entries dated start to end (both included); 0 for one
    with none."""
    codes = list(codes)
    got = dict(db.execute(
        select(Account.code, func.sum(JournalLine.debit - JournalLine.credit))
        .join(JournalLine, and_(JournalLine.tenant_id == Account.tenant_id, JournalLine.account_id == Account.id))
        .join(JournalEntry, and_(JournalEntry.tenant_id == JournalLine.tenant_id, JournalEntry.id == JournalLine.entry_id))
        .where(Account.tenant_id == tenant_id, Account.code.in_(codes), JournalEntry.entry_date >= start,
               JournalEntry.entry_date <= end)
        .group_by(Account.code)).all())
    return {c: Decimal(got.get(c) or 0).quantize(CENT) for c in codes}


def profit_and_loss(db: Session, tenant_id: int, as_of: date | None = None):
    tb = trial_balance(db, tenant_id, as_of)
    income = sum(-r["balance"] for r in tb if r["type"] == "income")
    expense = sum(r["balance"] for r in tb if r["type"] == "expense")
    return {"income": income, "expense": expense, "net_profit": income - expense}


# ---- period close
def _month(month: str) -> tuple[date, date]:
    """First and last day of a month given as YYYY-MM."""
    try:
        year, number = int(month[:4]), int(month[5:7])
        first = date(year, number, 1)
        nxt = date(year + number // 12, number % 12 + 1, 1)
    except ValueError:
        raise DomainError(422, "A period is a month: YYYY-MM") from None
    if len(month) != 7 or month[4] != "-":
        raise DomainError(422, "A period is a month: YYYY-MM")
    return first, nxt - timedelta(days=1)


def _ended(s: FinanceSettings, last: date) -> None:
    if last >= _today(s):
        raise DomainError(409, "That month has not ended yet", {"today": _today(s).isoformat()})


def _money(x) -> Decimal:
    return Decimal(str(x)).quantize(CENT)


def close_checks(db: Session, tenant_id: int, as_of: date) -> list[dict]:
    """The pre-close checks as of a day: the trial balance balances, GL inventory (1200) equals the stock valuation
    (both from what is dated on or before the day), and the stock ledger reconciles to the stock balances (as a
    whole: the balances have no history)."""
    tb = trial_balance(db, tenant_id, as_of)
    debit, credit = _money(sum(r["debit"] for r in tb)), _money(sum(r["credit"] for r in tb))
    gl = _money(next((r["balance"] for r in tb if r["code"] == "1200"), 0))
    stock = _money(inventory.stock_value_as_of(db, tenant_id, as_of))
    rec = inventory.reconcile(db, tenant_id)
    return [
        {"check": "trial_balance_balances", "ok": debit == credit,
         "detail": {"total_debit": str(debit), "total_credit": str(credit)}},
        {"check": "gl_inventory_equals_stock_valuation", "ok": gl == stock,
         "detail": {"gl_inventory": str(gl), "stock_valuation": str(stock)}},
        {"check": "stock_ledger_reconciles_to_balances", "ok": rec["consistent"],
         "detail": {"count": len(rec["mismatches"]), "mismatches": rec["mismatches"][:20]}},
    ]


def period_status(db: Session, tenant_id: int) -> dict:
    s = _settings(db, tenant_id)
    return {"timezone": s.timezone, "today": _today(s), "closed_through": s.closed_through}


def close_check(db: Session, tenant_id: int, month: str) -> dict:
    """The pre-close checks of a month that has ended, closing nothing. Holds the settings row like a close does, so
    no posting lands between the checks; the caller rolls back."""
    _, last = _month(month)
    s = _settings(db, tenant_id, lock="close")
    _ended(s, last)
    checks = close_checks(db, tenant_id, last)
    return {"through": month, "as_of": last, "ok": all(c["ok"] for c in checks), "checks": checks}


def close_period(db: Session, ctx: Ctx, month: str) -> dict:
    """Closes the books through the last day of month, and so every earlier month, once the pre-close checks pass as
    of that day (409 listing every failure otherwise). The checks are returned and stored in the audit log."""
    _, last = _month(month)
    s = _settings(db, ctx.tenant_id, lock="close")   # waits for the postings in progress; no new one starts meanwhile
    _ended(s, last)
    if s.closed_through is not None and last <= s.closed_through:
        raise DomainError(409, "That month is already closed", {"closed_through": s.closed_through.isoformat()})
    checks = close_checks(db, ctx.tenant_id, last)
    failed = [c["check"] for c in checks if not c["ok"]]
    if failed:
        raise DomainError(409, "Pre-close checks failed",
                          {"through": month, "as_of": last.isoformat(), "failed": failed, "checks": checks})
    before, s.closed_through = s.closed_through, last
    audit(db, ctx, "period", int(month.replace("-", "")), "close",
          {"through": month, "closed_through": {"from": _iso(before), "to": last.isoformat()}, "checks": checks})
    return {"through": month, "closed_through": last, "checks": checks}


def reopen_period(db: Session, ctx: Ctx, month: str, reason: str) -> dict:
    """Reopens month and every later month: the books stay closed through the day before it."""
    first, last = _month(month)
    s = _settings(db, ctx.tenant_id, lock="close")
    if s.closed_through is None or s.closed_through < last:
        raise DomainError(409, "That month is not closed", {"closed_through": _iso(s.closed_through)})
    before, s.closed_through = s.closed_through, first - timedelta(days=1)
    audit(db, ctx, "period", int(month.replace("-", "")), "reopen",
          {"from": month, "reason": reason, "closed_through": {"from": before.isoformat(), "to": _iso(s.closed_through)}})
    return {"reopened_from": month, "closed_through": s.closed_through}
