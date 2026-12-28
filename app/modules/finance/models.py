from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import CheckConstraint, Date, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, Money, one_of, tenant_unique, tfk, utcnow


ACCOUNT_TYPES = ("asset", "liability", "equity", "income", "expense")
# What a journal entry records (ref_type, with ref_id the document); a new kind of posting adds its value by migration.
JOURNAL_REF_TYPES = ("OPENING", "PO_RECEIPT", "SUPPLIER_BILL", "SUPPLIER_PAYMENT", "SO_SHIP", "INVOICE", "PAYMENT",
                     "RECEIPT", "SO_RETURN", "CREDIT_NOTE", "REFUND", "VENDOR_RETURN", "DEBIT_NOTE", "VENDOR_PAYMENT")


class Account(Base):
    __tablename__ = "accounts"
    __table_args__ = (UniqueConstraint("tenant_id", "code"), tenant_unique("accounts"),
                      one_of("accounts", "type", ACCOUNT_TYPES))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    code: Mapped[str] = mapped_column(String(10))
    name: Mapped[str] = mapped_column(String(100))
    type: Mapped[str] = mapped_column(String(10))  # asset|liability|income|expense


DEFAULT_TIMEZONE = "Asia/Kolkata"


class FinanceSettings(Base):
    """One row per company: the time zone of its business dates (a posting is dated with the company's own date), and
    the last day of its closed books: no posting may be dated on or before closed_through (null: nothing closed).
    Postings hold this row FOR KEY SHARE until they commit, closing and reopening hold it FOR UPDATE."""
    __tablename__ = "finance_settings"
    __table_args__ = (CheckConstraint("closed_through IS NULL OR EXTRACT(DAY FROM closed_through + 1) = 1",
                                      name="ck_finance_settings_month_end").ddl_if(dialect="postgresql"),)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    timezone: Mapped[str] = mapped_column(String(64), default=DEFAULT_TIMEZONE, server_default=DEFAULT_TIMEZONE)
    closed_through: Mapped[date | None] = mapped_column(Date, nullable=True)   # always a month's last day


class JournalEntry(Base):
    """Append-only, like its lines. A reversal is a new entry with the original's lines, debit and credit swapped, for the
    same document (reverses_id), at most one per entry, never of another reversal (database triggers check it)."""
    __tablename__ = "journal_entries"
    __table_args__ = (tenant_unique("journal_entries"), Index("ix_journal_ref", "tenant_id", "ref_type", "ref_id"),
                      one_of("journal_entries", "ref_type", JOURNAL_REF_TYPES), tfk("journal_entries", "user_id", "users"),
                      Index("ix_journal_entries_date", "tenant_id", "entry_date"),
                      tfk("journal_entries", "reverses_id", "journal_entries"),
                      UniqueConstraint("reverses_id", name="uq_journal_entries_reverses_id"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    ref_type: Mapped[str] = mapped_column(String(20))
    ref_id: Mapped[int] = mapped_column(Integer)
    memo: Mapped[str] = mapped_column(String(200), default="")
    entry_date: Mapped[date] = mapped_column(Date)   # business (posting) date, in the company's time zone
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)       # who posted it (null: before 0.2.6)
    reverses_id: Mapped[int | None] = mapped_column(Integer, nullable=True)   # the entry this one reverses
    lines: Mapped[list["JournalLine"]] = relationship(cascade="all, delete-orphan")


class JournalLine(Base):
    __tablename__ = "journal_lines"
    __table_args__ = (CheckConstraint("debit >= 0 AND credit >= 0", name="ck_journal_non_negative"),
                      CheckConstraint("(debit = 0) <> (credit = 0)", name="ck_journal_lines_one_side"),
                      tfk("journal_lines", "entry_id", "journal_entries"), tfk("journal_lines", "account_id", "accounts"),
                      Index("ix_journal_lines_entry", "entry_id"), Index("ix_journal_lines_account", "account_id"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(Integer)
    entry_id: Mapped[int] = mapped_column(Integer)
    account_id: Mapped[int] = mapped_column(Integer)
    debit: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"))
    credit: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"))
