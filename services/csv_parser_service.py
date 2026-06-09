"""CSV parsing service — encoding detection, column mapping, amount cleaning.

Core pipeline adapted from bank2ynab's DataframeHandler + transactionfile_reader:
  detect encoding → map columns → clean amounts → parse dates → normalize

Our extension: YAML-driven column mapping (name-based, not position-based),
support for both 'separate_columns' and 'single_column_with_direction' amount modes.
"""

import csv
import logging
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from io import StringIO
from pathlib import Path
from typing import Any

import chardet

logger = logging.getLogger(__name__)

# ── Encoding detection (adapted from bank2ynab transactionfile_reader.detect_encoding) ──


def detect_encoding(file_path: str | Path, hint_encoding: str = "UTF-8") -> str:
    """Detect file encoding with chardet, fall back to configured encoding.

    Args:
        file_path: Path to the CSV file.
        hint_encoding: Encoding from bank config, used as fallback.

    Returns:
        Encoding string usable with open().
    """
    with open(file_path, "rb") as f:
        raw = f.read()
        result = chardet.detect(raw)
        if result["confidence"] and result["confidence"] > 0.6 and result["encoding"]:
            enc = result["encoding"]
            # Normalize common Chinese encoding names
            enc_norm = enc.lower().replace("-", "").replace("_", "")
            if enc_norm in ("gb2312", "gb18030"):
                enc = "gbk"  # GBK is superset of GB2312
            logger.info(f"Detected encoding: {enc} (confidence: {result['confidence']:.0%})")
            return enc

    logger.info(f"chardet confidence low ({result['confidence']:.0%}), using configured encoding: {hint_encoding}")

    # Try the hint encoding to verify it works
    try:
        with open(file_path, encoding=hint_encoding) as f:
            f.read(100)
        return hint_encoding
    except (UnicodeDecodeError, LookupError):
        # If hint fails, try common Chinese encodings
        for enc in ("gbk", "gb2312", "gb18030", "utf-8"):
            try:
                with open(file_path, encoding=enc) as f:
                    f.read(100)
                logger.info(f"Fallback to encoding: {enc}")
                return enc
            except (UnicodeDecodeError, LookupError):
                continue
    return hint_encoding


# ── Column mapping ───────────────────────────────────────────────────


def map_columns(
    csv_headers: list[str],
    column_mapping: dict[str, list[str]],
) -> dict[str, int]:
    """Map CSV header names to standard field names using config.

    Args:
        csv_headers: Actual column names from the CSV file.
        column_mapping: Config mapping: {standard_field: [possible_csv_names]}.

    Returns:
        Dict mapping standard_field → column index in CSV.

    Raises:
        ValueError: If a required field cannot be mapped.
    """
    result: dict[str, int] = {}
    # Normalize headers: strip whitespace, normalize fullwidth chars
    clean_headers = [_normalize_header(h) for h in csv_headers]
    logger.debug(f"CSV headers (cleaned): {clean_headers}")

    for std_field, candidates in column_mapping.items():
        for candidate in candidates:
            clean_candidate = _normalize_header(candidate)
            for idx, header in enumerate(clean_headers):
                if header == clean_candidate:
                    result[std_field] = idx
                    break
            if std_field in result:
                break

    return result


def _normalize_header(header: str) -> str:
    """Normalize a CSV header name: strip, lowercase, fullwidth → halfwidth."""
    result = header.strip().lower()
    # Fullwidth ASCII → halfwidth
    result = result.translate(
        str.maketrans(
            "（）．，：；！？＂＃＄％＆＇＊＋－／＜＝＞＠［＼］＾＿｀｛｜｝～",
            "().,:;!?\"#$%&'*+-/<=>@[\\]^_`{|}~",
        )
    )
    # Fullwidth digits → halfwidth
    result = result.translate(str.maketrans("０１２３４５６７８９", "0123456789"))
    return result


# ── Amount cleaning (adapted from bank2ynab clean_monetary_values) ───


def clean_amount(raw: str, remove_chars: list[str] | None = None) -> Decimal:
    """Clean a monetary string into a Decimal value.

    Handles: thousand separators, currency symbols, whitespace, empty values.

    Args:
        raw: Raw amount string (e.g. "1,000.00", "¥ 1,234.56", "326").
        remove_chars: Additional characters to strip.

    Returns:
        Decimal value.
    """
    if remove_chars is None:
        remove_chars = [",", " ", "¥", "￥"]

    if raw is None:
        return Decimal("0")

    s = str(raw).strip()
    if s == "":
        return Decimal("0")

    for ch in remove_chars:
        s = s.replace(ch, "")

    # If after cleaning we have an empty string
    if s == "":
        return Decimal("0")

    try:
        return Decimal(s)
    except InvalidOperation:
        # Try removing non-numeric chars except . and -
        s = re.sub(r"[^\d.\-]", "", s)
        if s == "" or s == "." or s == "-":
            return Decimal("0")
        return Decimal(s)


def combine_debit_credit(debit_raw: str, credit_raw: str, remove_chars: list[str] | None = None) -> Decimal:
    """Combine separate debit/credit columns into a signed amount.

    Positive = credit (income), Negative = debit (expense).
    """
    debit = clean_amount(debit_raw, remove_chars)
    credit = clean_amount(credit_raw, remove_chars)

    if debit > 0 and credit > 0:
        logger.warning("Both debit and credit have values — using credit - debit")
    if debit > 0:
        return -debit
    if credit > 0:
        return credit
    return Decimal("0")


def apply_direction(amount_raw: str, direction_raw: str, direction_values: dict) -> Decimal:
    """Apply sign to amount based on a direction flag column.

    Args:
        amount_raw: Raw amount string (positive).
        direction_raw: Direction flag (e.g. '借' or '贷').
        direction_values: Mapping of debit/credit to possible flag values.
    """
    amount = clean_amount(amount_raw)
    if amount == 0:
        return Decimal("0")

    # Normalize direction string
    d = direction_raw.strip().lower() if direction_raw else ""

    debit_flags = [f.lower() for f in direction_values.get("debit", ["借", "支出"])]
    credit_flags = [f.lower() for f in direction_values.get("credit", ["贷", "收入"])]

    if any(d == flag or flag in d for flag in debit_flags):
        return -amount
    if any(d == flag or flag in d for flag in credit_flags):
        return amount

    logger.warning(f"Unknown direction flag '{direction_raw}', keeping as positive")
    return amount


# ── Date parsing ─────────────────────────────────────────────────────


def parse_date(raw: str, date_format: str = "%Y-%m-%d") -> date | None:
    """Parse a date string using the configured format.

    Args:
        raw: Raw date string.
        date_format: strptime format string.

    Returns:
        date object, or None if unparseable.
    """
    if not raw or str(raw).strip() == "":
        return None
    s = str(raw).strip()
    try:
        dt = datetime.strptime(s, date_format)
        return dt.date()
    except ValueError:
        # Try with time component (bank2ynab pattern)
        try:
            dt = datetime.strptime(s, date_format + " %H:%M:%S")
            return dt.date()
        except ValueError:
            logger.warning(f"Failed to parse date '{s}' with format '{date_format}'")
            return None


# ── Main parser ──────────────────────────────────────────────────────


class CSVParser:
    """Parse a bank CSV file into a list of normalized transaction dicts."""

    def __init__(self, config: dict):
        """
        Args:
            config: Bank config dict (from YAML or DB), containing:
                - encoding, skip_rows, header_row, delimiter
                - columns: {standard_field: [csv_names]}
                - date_format
                - amount: {mode, remove_chars, ...}
        """
        self.encoding_hint = config.get("encoding", "UTF-8")
        self.skip_rows = config.get("skip_rows", 0)
        self.header_row = config.get("header_row", 0)
        self.delimiter = config.get("delimiter", ",")
        self.column_mapping = config.get("columns", {})
        self.date_format = config.get("date_format", "%Y-%m-%d")
        self.amount_config = config.get("amount", {})
        self.remove_chars = self.amount_config.get("remove_chars", [",", " "])

    def parse(self, file_path: str | Path) -> list[dict[str, Any]]:
        """Parse a bank CSV file into normalized transaction dicts.

        Returns:
            List of dicts with keys: transaction_date, posting_date, amount,
            amount_raw, direction_raw, summary, counterparty, counterparty_account,
            balance, serial_no, currency, raw_row.
        """
        # 1. Detect encoding
        encoding = detect_encoding(file_path, self.encoding_hint)

        # 2. Read CSV
        with open(file_path, encoding=encoding, newline="") as f:
            # Skip header rows before the actual CSV content
            for _ in range(self.skip_rows):
                f.readline()

            reader = csv.reader(f, delimiter=self.delimiter)

            # Skip to header row
            rows = list(reader)

        if len(rows) <= self.header_row:
            logger.warning(f"File {file_path} has no data rows")
            return []

        headers = rows[self.header_row]
        data_rows = rows[self.header_row + 1:]

        # 3. Map columns
        col_map = map_columns(headers, self.column_mapping)
        logger.info(f"Column mapping: {col_map}")

        # 4. Parse each row
        results = []
        for row_idx, row in enumerate(data_rows):
            # Skip completely empty rows (bank2ynab: skip_blank_lines)
            if all(cell.strip() == "" for cell in row):
                continue

            # Skip rows with "A null transaction" or similar patterns
            if row and "null transaction" in str(row[0]).lower():
                continue

            try:
                parsed = self._parse_row(row, col_map)
                parsed["_row_number"] = row_idx + self.header_row + self.skip_rows + 2  # 1-based including header
                results.append(parsed)
            except Exception as e:
                logger.warning(f"Row {row_idx + self.header_row + 2}: parse error — {e}")

        logger.info(f"Parsed {len(results)} transactions from {file_path}")
        return results

    def _parse_row(self, row: list[str], col_map: dict[str, int]) -> dict[str, Any]:
        """Parse a single CSV row into a normalized transaction dict."""
        result: dict[str, Any] = {}
        raw_row = {str(i): cell for i, cell in enumerate(row)}
        result["raw_row"] = raw_row

        # Safe column getter
        def get_col(name: str) -> str:
            idx = col_map.get(name)
            if idx is not None and idx < len(row):
                return row[idx]
            return ""

        # date
        result["transaction_date"] = parse_date(get_col("transaction_date"), self.date_format)
        result["posting_date"] = parse_date(
            get_col("posting_date"), self.date_format
        ) if "posting_date" in col_map else None

        # amount — depends on mode
        mode = self.amount_config.get("mode", "separate_columns")
        if mode == "single_column_with_direction":
            amount_raw = get_col(self.amount_config.get("amount_column", "amount"))
            direction_raw = get_col(self.amount_config.get("direction_column", "direction"))
            result["amount_raw"] = amount_raw
            result["direction_raw"] = direction_raw
            result["amount"] = apply_direction(
                amount_raw, direction_raw, self.amount_config.get("direction_values", {})
            )
        else:  # separate_columns
            debit_col = self.amount_config.get("debit_column", "debit_amount")
            credit_col = self.amount_config.get("credit_column", "credit_amount")
            debit_raw = get_col(debit_col) if debit_col in col_map else ""
            credit_raw = get_col(credit_col) if credit_col in col_map else ""
            result["amount_raw"] = f"debit:{debit_raw}|credit:{credit_raw}"
            result["direction_raw"] = "借" if debit_raw and debit_raw.strip() else "贷" if credit_raw and credit_raw.strip() else ""
            result["amount"] = combine_debit_credit(debit_raw, credit_raw, self.remove_chars)

        # other fields
        result["summary"] = get_col("summary").strip()
        result["counterparty"] = get_col("counterparty").strip() or None
        result["counterparty_account"] = get_col("counterparty_account").strip() or None
        result["balance"] = clean_amount(get_col("balance"), self.remove_chars) if "balance" in col_map else None
        result["serial_no"] = get_col("serial_no").strip() or get_col("serial_no_formal").strip()
        result["currency"] = get_col("currency").strip() or "CNY"
        result["bank_name"] = get_col("bank_name").strip() or None

        return result
