"""Chart of accounts and the general ledger. Only this module writes journal entries."""
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import DomainError

from .models import Account, JournalEntry, JournalLine

CHART = [("1000", "Cash", "asset"), ("1100", "Accounts Receivable", "asset"),
         ("1200", "Inventory", "asset"), ("2000", "Accounts Payable", "liability"),
         ("2100", "GST Payable", "liability"), ("4000", "Sales", "income"),
         ("5000", "Cost of Goods Sold", "expense")]
CENT = Decimal("0.01")


def seed_accounts(db: Session, tenant_id: int):
    for code, name, typ in CHART:
        db.add(Account(tenant_id=tenant_id, code=code, name=name, type=typ))
    db.flush()


def ensure_account(db: Session, tenant_id: int, code: str, name: str, type_: str) -> None:
    """Create the account unless this tenant already has one with that code."""
    if not db.scalar(select(Account.id).where(Account.tenant_id == tenant_id, Account.code == code)):
        db.add(Account(tenant_id=tenant_id, code=code, name=name, type=type_))
        db.flush()


def post_journal(db: Session, tenant_id: int, ref_type: str, ref_id: int, memo: str,
                 lines: list[tuple[str, Decimal, Decimal]]):
    """lines = [(account_code, debit, credit)]. Refuses unbalanced entries."""
    lines = [(c, Decimal(d).quantize(CENT), Decimal(k).quantize(CENT)) for c, d, k in lines]
    if sum(d for _, d, _ in lines) != sum(k for _, _, k in lines):
        raise DomainError(500, "Unbalanced journal entry", {"ref": f"{ref_type}:{ref_id}"})
    accts = {a.code: a.id for a in db.scalars(select(Account).where(Account.tenant_id == tenant_id))}
    entry = JournalEntry(tenant_id=tenant_id, ref_type=ref_type, ref_id=ref_id, memo=memo)
    for code, d, k in lines:
        if d or k:
            entry.lines.append(JournalLine(account_id=accts[code], debit=d, credit=k))
    db.add(entry)
    db.flush()
    return entry


def trial_balance(db: Session, tenant_id: int):
    rows = db.execute(
        select(Account.code, Account.name, Account.type,
               func.coalesce(func.sum(JournalLine.debit), 0),
               func.coalesce(func.sum(JournalLine.credit), 0))
        .select_from(Account)
        .outerjoin(JournalLine, JournalLine.account_id == Account.id)
        .where(Account.tenant_id == tenant_id)
        .group_by(Account.id).order_by(Account.code)).all()
    return [{"code": c, "name": n, "type": t, "debit": d, "credit": k, "balance": d - k}
            for c, n, t, d, k in rows]


def profit_and_loss(db: Session, tenant_id: int):
    tb = trial_balance(db, tenant_id)
    income = sum(-r["balance"] for r in tb if r["type"] == "income")
    expense = sum(r["balance"] for r in tb if r["type"] == "expense")
    return {"income": income, "expense": expense, "net_profit": income - expense}
