# -*- coding: utf-8 -*-
"""Quick verification: run matching engine against test fixtures.

Uses column indices to avoid Chinese character encoding issues.
"""
import csv
import re
import sys
from datetime import date
from decimal import Decimal

sys.path.insert(0, ".")

from services.matching_service import MatchingEngine, ReconTransaction


def load_icbc(path):
    """ICBC CSV columns: 0=date, 1=serial, 2=summary, 3=debit, 4=credit,
    5=balance, 6=counterparty_acct, 7=counterparty, 8=bank, 9=purpose"""
    txs = []
    with open(path, encoding="gbk") as f:
        reader = csv.reader(f)
        header = next(reader)  # skip header
        for i, row in enumerate(reader, 1):
            trans_date = row[0].strip()
            serial = row[1].strip()
            summary = row[2].strip()
            debit_str = (row[3] or "0").strip()
            credit_str = (row[4] or "0").strip()
            counterparty_account = (row[6] or "").strip()
            counterparty = (row[7] or "").strip()
            # Clean: remove commas, quotes
            debit_str = re.sub(r'[",\s]', "", debit_str)
            credit_str = re.sub(r'[",\s]', "", credit_str)
            debit = Decimal(debit_str) if debit_str else Decimal("0")
            credit = Decimal(credit_str) if credit_str else Decimal("0")
            amount = credit - debit
            txs.append(
                ReconTransaction(
                    id=f"icbc_{i}",
                    source="bank",
                    transaction_date=date(2025, int(trans_date[4:6]), int(trans_date[6:8])),
                    amount=amount,
                    counterparty=counterparty,
                    counterparty_account=counterparty_account,
                    summary=summary,
                    serial_no=serial,
                )
            )
    return txs


def load_cmb(path):
    """CMB CSV columns: 0=date, 1=value_date, 2=serial, 3=summary,
    4=direction, 5=amount, 6=balance, 7=counterparty, 8=cp_acct, 9=cp_bank, 10=purpose"""
    txs = []
    with open(path, encoding="utf-8") as f:
        reader = csv.reader(f)
        header = next(reader)
        for i, row in enumerate(reader, 1):
            trans_date = row[0].strip()
            serial = row[2].strip()
            summary = row[3].strip()
            direction = (row[4] or "").strip()
            amount_str = (row[5] or "0").strip()
            counterparty = (row[7] or "").strip()
            counterparty_account = (row[8] or "").strip()
            amount = Decimal(amount_str)
            if direction == "借":  # 借
                amount = -amount
            txs.append(
                ReconTransaction(
                    id=f"cmb_{i}",
                    source="bank",
                    transaction_date=date.fromisoformat(trans_date),
                    amount=amount,
                    counterparty=counterparty,
                    counterparty_account=counterparty_account,
                    summary=summary,
                    serial_no=serial,
                )
            )
    return txs


def load_boc(path):
    """BOC CSV columns: 0=date, 1=posting_date, 2=serial, 3=summary,
    4=debit, 5=credit, 6=balance, 7=cp_acct, 8=counterparty, 9=currency"""
    txs = []
    with open(path, encoding="utf-8") as f:
        reader = csv.reader(f)
        header = next(reader)
        for i, row in enumerate(reader, 1):
            trans_date = row[0].strip()
            serial = row[2].strip()
            summary = row[3].strip()
            debit_str = (row[4] or "0").strip()
            credit_str = (row[5] or "0").strip()
            counterparty_account = (row[7] or "").strip()
            counterparty = (row[8] or "").strip()
            debit = Decimal(debit_str) if debit_str else Decimal("0")
            credit = Decimal(credit_str) if credit_str else Decimal("0")
            amount = credit - debit
            txs.append(
                ReconTransaction(
                    id=f"boc_{i}",
                    source="bank",
                    transaction_date=date.fromisoformat(trans_date.replace("/", "-")),
                    amount=amount,
                    counterparty=counterparty,
                    counterparty_account=counterparty_account,
                    summary=summary,
                    serial_no=serial,
                )
            )
    return txs


def load_gl(path):
    """GL CSV columns: 0=voucher, 1=date, 2=summary, 3=code, 4=name,
    5=debit, 6=credit, 7=counterparty, 8=counterparty_account"""
    txs = []
    with open(path, encoding="utf-8") as f:
        reader = csv.reader(f)
        header = next(reader)
        for i, row in enumerate(reader, 1):
            voucher = row[0].strip()
            posting_date = row[1].strip()
            summary = row[2].strip()
            debit = Decimal((row[5] or "0").strip())
            credit = Decimal((row[6] or "0").strip())
            counterparty = (row[7] or "").strip()
            counterparty_account = (row[8] or "").strip() if len(row) > 8 else ""
            txs.append(
                ReconTransaction(
                    id=f"gl_{i}",
                    source="ledger",
                    transaction_date=date.fromisoformat(posting_date),
                    amount=credit - debit,
                    counterparty=counterparty,
                    counterparty_account=counterparty_account,
                    summary=summary,
                    serial_no=voucher,
                    voucher_no=voucher,
                )
            )
    return txs


async def main():
    bank_txs = []
    bank_txs += load_icbc("tests/fixtures/banks/icbc_202505.csv")
    bank_txs += load_cmb("tests/fixtures/banks/cmb_202505.csv")
    bank_txs += load_boc("tests/fixtures/banks/boc_202505.csv")
    gl_txs = load_gl("tests/fixtures/general_ledger_202505.csv")

    print(f"Bank TXs: {len(bank_txs)}, GL entries: {len(gl_txs)}")

    engine = MatchingEngine()
    report = await engine.reconcile(bank_txs, gl_txs)

    print()
    print("=== Results ===")
    print(f"Total bank: {report.total_bank}, Total ledger: {report.total_ledger}")
    print(f"Pass 1 (exact): {report.pass1_count}")
    print(f"Pass 2 (date): {report.pass2_count}")
    print(f"Matched: {report.matched_count}")
    print(f"Unmatched bank: {report.unmatched_bank_count}")
    print(f"Unmatched ledger: {report.unmatched_ledger_count}")
    print(f"Rejected: {report.rejected_count}")

    print()
    print("=== Matched ===")
    for m in report.matched:
        print(
            f"  {m.pass_label:6s} | bank: {m.bank_tx.serial_no[:24]:24s} | "
            f"GL: {(m.ledger_tx.voucher_no or m.ledger_tx.serial_no):15s} | "
            f"bank_amt={m.bank_tx.amount!s:>10s} | GL_amt={m.ledger_tx.amount!s:>10s} | "
            f"conf={m.confidence:.2f} | date_diff={m.date_diff_days}d"
        )

    if report.rejected:
        print()
        print("=== Rejected ===")
        for r in report.rejected:
            print(f"  {r.tx.serial_no} | {r.reason}")

    if report.unmatched_bank:
        print()
        print("=== Unmatched bank ===")
        for tx in report.unmatched_bank:
            reason = tx.raw_data.get("unmatched_reason", "-")
            print(
                f"  {tx.serial_no[:24]:24s} | {tx.transaction_date!s:10s} | "
                f"{str(tx.amount):>10s} | {tx.summary[:30]:30s} | {reason}"
            )

    if report.unmatched_ledger:
        print()
        print("=== Unmatched ledger ===")
        for tx in report.unmatched_ledger:
            reason = tx.raw_data.get("unmatched_reason", "-")
            print(
                f"  {(tx.voucher_no or tx.serial_no):15s} | {tx.transaction_date!s:10s} | "
                f"{str(tx.amount):>10s} | {tx.summary[:30]:30s} | {reason}"
            )

    # Verification
    print()
    print("=== Expected vs Actual ===")
    checks = [
        ("Pass 1", 13, report.pass1_count),
        ("Pass 2", 1, report.pass2_count),
        ("Unmatched bank", 4, report.unmatched_bank_count),
        ("Unmatched ledger", 2, report.unmatched_ledger_count),
        ("Rejected", 1, report.rejected_count),
        ("Total bank TXs", 19, report.total_bank),
        ("Total GL entries", 16, report.total_ledger),
    ]
    all_pass = True
    for label, expected, actual in checks:
        status = "PASS" if expected == actual else "FAIL"
        if expected != actual:
            all_pass = False
        print(f"  [{status}] {label}: expected {expected}, got {actual}")

    if all_pass:
        print("\nAll checks PASSED!")
    else:
        print("\nDifferences found, needs adjustment")

    sys.exit(0 if all_pass else 1)


if __name__ == "__main__":
    import asyncio
    asyncio.run(main())
