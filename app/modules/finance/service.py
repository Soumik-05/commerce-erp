"""Chart of accounts and the general ledger. Only this module writes journal entries.

Business dates (roadmap 0.2.5): every journal entry and stock movement carries the date it is posted on, the company's
own date (finance_settings.timezone, India by default) rather than the UTC timestamp of created_at. A posting may be
dated earlier than today, never later, and a document's postings stay in date order (inventory keeps each item's
movements at a warehouse in date order too), so the books as of any date are a real point in their history."""
from collections.abc import Iterable
from datetime import date, datetime, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.core.errors import DomainError

from .models import Account, FinanceSettings, JournalEntry, JournalLine

CHART = [("1000", "Cash", "asset"), ("1100", "Accounts Receivable", "asset"),
         ("1200", "Inventory", "asset"), ("2000", "Accounts Payable", "liability"),
         ("2100", "GST Payable", "liability"), ("4000", "Sales", "income"),
         ("5000", "Cost of Goods Sold", "expense")]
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


def today(db: Session, tenant_id: int) -> date:
    """The company's date now, in its own time zone: the business date of a posting made now."""
    zone = db.scalar(select(FinanceSettings.timezone).where(FinanceSettings.tenant_id == tenant_id))
    if zone is None:
        raise RuntimeError(f"company {tenant_id} has no finance_settings row (open_books() creates it)")
    return clock().astimezone(ZoneInfo(zone)).date()


def posting_date(db: Session, tenant_id: int, requested: date | None = None,
                 document: Iterable[tuple[str, int]] = ()) -> date:
    """The business date of a posting about to be made: requested, or the company's today. Refused when after the
    company's today (422), or before a posting the document already has (409). document: the (ref_type, ref_id) of
    the document's journal entries. Call it before locking stock rows; post it with the date it returns."""
    now = today(db, tenant_id)
    day = requested or now
    if day > now:
        raise DomainError(422, "Posting date cannot be in the future", {"today": now.isoformat()})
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
                 lines: list[tuple[str, Decimal, Decimal]], *, entry_date: date):
    """lines = [(account_code, debit, credit)], dated entry_date. Refuses unbalanced entries."""
    lines = [(c, Decimal(d).quantize(CENT), Decimal(k).quantize(CENT)) for c, d, k in lines]
    if sum(d for _, d, _ in lines) != sum(k for _, _, k in lines):
        raise DomainError(500, "Unbalanced journal entry", {"ref": f"{ref_type}:{ref_id}"})
    accts = {a.code: a.id for a in db.scalars(select(Account).where(Account.tenant_id == tenant_id))}
    entry = JournalEntry(tenant_id=tenant_id, ref_type=ref_type, ref_id=ref_id, memo=memo, entry_date=entry_date)
    for code, d, k in lines:
        if d or k:
            entry.lines.append(JournalLine(account_id=accts[code], debit=d, credit=k))
    db.add(entry)
    db.flush()
    return entry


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


def profit_and_loss(db: Session, tenant_id: int, as_of: date | None = None):
    tb = trial_balance(db, tenant_id, as_of)
    income = sum(-r["balance"] for r in tb if r["type"] == "income")
    expense = sum(r["balance"] for r in tb if r["type"] == "expense")
    return {"income": income, "expense": expense, "net_profit": income - expense}
