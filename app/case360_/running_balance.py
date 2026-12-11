import re
from collections import defaultdict
from datetime import datetime, timedelta
from app.case360_._blob_helpers import load_from_blob
from app.case360_._formathelpers import safe_str


import sys
import os
sys.stdout.reconfigure(encoding='utf-8')
sys.stderr.reconfigure(encoding='utf-8')
import logging

# Configure file-based logging for billing logs
log_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "app", "log")
os.makedirs(log_dir, exist_ok=True)
log_file = os.path.join(log_dir, "mcp_billing_server.log")

formatter = logging.Formatter("%(asctime)s | %(levelname)s | %(message)s")

# File handler
file_handler = logging.FileHandler(log_file, mode='a', encoding='utf-8')
file_handler.setLevel(logging.INFO)
file_handler.setFormatter(formatter)

# Stream handler for stderr
stream_handler = logging.StreamHandler(sys.stderr)
stream_handler.setLevel(logging.INFO)
stream_handler.setFormatter(formatter)

# Configure root logger
logger = logging.getLogger()
logger.setLevel(logging.INFO)
logger.addHandler(file_handler)
logger.addHandler(stream_handler)

# ── Running-balance start boundary ──────────────────────────────────
# Premiums are only allocated from this month onward.
# Payments / adjustments before this month are summed into an
# "initial balance" carried forward into the first active month.
RUNNING_BALANCE_START = "2023-01"

def _build_coverage_premium_by_month(coverage_periods: dict, current_month_cutoff: datetime | None = None) -> dict[str, float]:
    """
    Expand coverage periods into a dict of {YYYY-MM: total_premium_for_that_month}.
    Premiums are summed if multiple coverage periods overlap the same month.
    Includes months from RUNNING_BALANCE_START through each coverage end month.
    
    Args:
        coverage_periods: Dictionary of coverage periods with premium info
        current_month_cutoff: If provided, coverage months are capped at this month.
                             Will be extended to include next month only if invoice
                             periods for next month already exist in the billing data.
    
    Returns:
        Dictionary mapping YYYY-MM to total premium for that month
    """
    premium_by_month: dict[str, float] = defaultdict(float)
    rb_start_dt = datetime.strptime(RUNNING_BALANCE_START, "%Y-%m").replace(day=1)

    for (_start_str, _end_str), cov in coverage_periods.items():
        start = cov["start_date"].replace(day=1)
        end = cov["end_date"].replace(day=1)
        if current_month_cutoff is not None:
            end = min(end, current_month_cutoff)

        # Clamp start to RUNNING_BALANCE_START
        if start < rb_start_dt:
            start = rb_start_dt

        current = start
        while current <= end:
            premium_by_month[current.strftime("%Y-%m")] += cov["net_premium"]
            if current.month == 12:
                current = current.replace(year=current.year + 1, month=1)
            else:
                current = current.replace(month=current.month + 1)
    return dict(premium_by_month)


def _build_active_coverage_months_from_subgroup_map(
    subgroup_coverage_map: dict[str, list] | None,
    current_month_cutoff: datetime | None = None,
) -> set[str]:
    """
    Build a set of active coverage months (YYYY-MM) from subgroup coverage ranges.

    This is used to ensure premium application respects actual active coverage windows,
    even when premium effective date ranges and coverage date ranges differ.
    """
    active_months: set[str] = set()
    if not subgroup_coverage_map:
        return active_months

    for _subgroup_id, ranges in subgroup_coverage_map.items():
        for cov_start_str, cov_end_str in (ranges or []):
            try:
                start = datetime.strptime(str(cov_start_str)[:10], "%Y-%m-%d").replace(day=1)
                # Treat None/empty/null end date as an active (open-ended) plan
                if not cov_end_str or str(cov_end_str).strip().lower() in ("", "none", "null"):
                    end = datetime(4000, 12, 31)
                else:
                    end = datetime.strptime(str(cov_end_str)[:10], "%Y-%m-%d").replace(day=1)
                if current_month_cutoff is not None:
                    end = min(end, current_month_cutoff)
                if end < start:
                    continue

                cursor = start
                while cursor <= end:
                    active_months.add(cursor.strftime("%Y-%m"))
                    if cursor.month == 12:
                        cursor = cursor.replace(year=cursor.year + 1, month=1)
                    else:
                        cursor = cursor.replace(month=cursor.month + 1)
            except (ValueError, TypeError):
                continue

    return active_months

def parse_datetime_flexible(date_str):
    """
    Parse datetime string in multiple formats, including nanosecond precision.
    
    Supported formats:
    - ISO 8601: 2025-06-24T15:50:52.279193000Z
    - Standard: 2025-06-24 15:50:52.279193000
    - With microseconds: 2025-06-24T15:50:52.279193Z
    - Date only: 2025-06-24
    """
    if not date_str or not isinstance(date_str, str):
        return None
    
    date_str = date_str.strip()
    
    if not date_str:
        return None
    
    # List of format patterns to try
    formats = [
        # ISO 8601 with nanoseconds
        "%Y-%m-%dT%H:%M:%S.%f",  # Will handle up to 6 digits, truncates rest
        # Standard format with space and nanoseconds
        "%Y-%m-%d %H:%M:%S.%f",
        # ISO 8601 without microseconds
        "%Y-%m-%dT%H:%M:%S",
        # Standard format without microseconds
        "%Y-%m-%d %H:%M:%S",
        # Date only
        "%Y-%m-%d",
        # ISO 8601 with Z timezone indicator
        "%Y-%m-%dT%H:%M:%SZ",
    ]
    
    # Remove timezone indicator if present
    if date_str.endswith('Z'):
        date_str = date_str[:-1]
    
    # Handle nanosecond precision by truncating to microseconds
    # Format: 2025-06-24 15:50:52.279193000 has 9 digits after decimal
    # Python's %f only handles 6 digits (microseconds)
    if '.' in date_str:
        parts = date_str.split('.')
        # Take only first 6 digits after decimal point
        microseconds = parts[1][:6]
        date_str = f"{parts[0]}.{microseconds}"
    
    for fmt in formats:
        try:
            parsed_date = datetime.strptime(date_str, fmt)
            return parsed_date
        except ValueError:
            continue
    raise ValueError(f"Date string '{date_str}' is not in a recognized format. Supported formats: ISO 8601, standard datetime, date only")


def _resolve_premium_month_cutoff_from_billing_data(
    billing_data: dict,
    default_cutoff: datetime,
) -> datetime:
    """
    Determine how far premiums should be projected based on available invoice periods.

    Bills are typically generated between the 6th-11th of each month depending on region.
    When a bill is generated during this window, it's usually billing for the NEXT month.
    
    Logic:
    1. If we find an invoice dated in the current month (on or after the 6th), assume it's
       billing for next month and extend cutoff by 1 month
    2. If we find an invoice dated in a future month, extend cutoff to that month
    3. Otherwise, return the default cutoff (current month)
    
    Args:
        billing_data: The billing account data containing invoice periods
        default_cutoff: The baseline cutoff month (typically current month)
    
    Returns:
        The extended cutoff month based on invoice generation dates
    """
    latest_invoice_month_start: datetime | None = None
    current_month_invoice_found_after_6th: bool = False
    now = datetime.now()
    # Normalize to midnight for consistent datetime comparison
    current_month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    
    billing_accounts = billing_data.get("subscriber", {}).get("billingAccounts", [])

    for account in billing_accounts:
        summary = account.get("accountFTSummary") or {}
        if not isinstance(summary, dict):
            continue

        invoice_periods = summary.get("invoicePeriods") or []
        if not isinstance(invoice_periods, list):
            continue

        for invoice in invoice_periods:
            if not isinstance(invoice, dict):
                continue

            invoice_date_str = (
                invoice.get("invoiceDate")
                or invoice.get("invActivityEndDt")
                or invoice.get("invPayDueDt")
            )
            if not invoice_date_str:
                continue

            try:
                invoice_dt = parse_datetime_flexible(str(invoice_date_str))
            except ValueError:
                continue

            if invoice_dt is None:
                continue

            invoice_month_start = invoice_dt.replace(day=1)
            
            # Check if invoice is in current month and dated on/after the 6th
            # (Bills generated 6-11th are typically for next month)
            if invoice_month_start == current_month_start and invoice_dt.day >= 5:
                current_month_invoice_found_after_6th = True
                logging.info(
                    "[RUNNING_BALANCE][INVOICE_CURRENT_MONTH_AFTER_6TH] invoice_date=%s (billing_for_next_month)",
                    invoice_dt.strftime("%Y-%m-%d"),
                )
            
            # Track latest invoice month for future invoices
            if latest_invoice_month_start is None or invoice_month_start > latest_invoice_month_start:
                latest_invoice_month_start = invoice_month_start

    # If we found an invoice in current month after the 6th, extend to next month
    if current_month_invoice_found_after_6th:
        if default_cutoff.month == 12:
            next_month = default_cutoff.replace(year=default_cutoff.year + 1, month=1)
        else:
            next_month = default_cutoff.replace(month=default_cutoff.month + 1)
        
        logging.info(
            "[RUNNING_BALANCE][PREMIUM_CUTOFF_EXTENDED] default=%s extended_to=%s reason=invoice_in_current_month_after_6th",
            default_cutoff.strftime("%Y-%m"),
            next_month.strftime("%Y-%m"),
        )
        return next_month
    
    # If we found invoices in future months, extend to latest
    if latest_invoice_month_start and latest_invoice_month_start > default_cutoff:
        logging.info(
            "[RUNNING_BALANCE][PREMIUM_CUTOFF_EXTENDED] default=%s extended_to=%s reason=future_invoice_period_found",
            default_cutoff.strftime("%Y-%m"),
            latest_invoice_month_start.strftime("%Y-%m"),
        )
        return latest_invoice_month_start
    
    logging.info(
        "[RUNNING_BALANCE][PREMIUM_CUTOFF_NO_EXTENSION] cutoff=%s (no_qualifying_invoice_periods_found)",
        default_cutoff.strftime("%Y-%m"),
    )
    return default_cutoff


def calculate_running_balance(monthly_payments, monthly_adjustments, monthly_premiums, initial_balance=0.0):
    # Ensure inputs are dictionaries
    if not isinstance(monthly_payments, dict):
        raise TypeError(f"monthly_payments must be a dict, got {type(monthly_payments).__name__}")
    if not isinstance(monthly_adjustments, dict):
        raise TypeError(f"monthly_adjustments must be a dict, got {type(monthly_adjustments).__name__}")
    if not isinstance(monthly_premiums, dict):
        raise TypeError(f"monthly_premiums must be a dict, got {type(monthly_premiums).__name__}")

    # Merge all months
    all_months = sorted(
        set(monthly_payments.keys()) |
        set(monthly_adjustments.keys()) |
        set(monthly_premiums.keys())
    )

    running_balance = initial_balance
    result = {}

    for month in all_months:
        premium = monthly_premiums.get(month, 0.0)
        payment = monthly_payments.get(month, 0.0)
        adjustment = monthly_adjustments.get(month, 0.0)

        # Calculate running balance: Payments and adjustments reduce balance, premiums add to it
        running_balance += premium + payment + adjustment

        result[month] = {
            "premium": premium,
            "payment": payment,
            "adjustment": adjustment,
            "running_balance": round(running_balance, 2)
        }
    final_running_bal = list(result.values())[-1]["running_balance"] if result else initial_balance

    return result, final_running_bal


def parse_credit_balance_output(llm_output: str) -> dict[str, float]:
    """
    Parses LLM output and returns a dict mapping account ID to credit balance float.
    Pattern: "Credit Balance for Billing Account ID 4990663317 = $-41,708.15"
    """
    result = {}
    
    # Pattern: "Credit Balance for Billing Account ID XXXXXX = $-X,XXX.XX"
    # Handles: commas in numbers, negative/positive values, with/without $ sign
    pattern = r"Credit Balance for Billing Account ID (\d+)\s*=\s*\$?\s*([-+]?\d+(?:,\d{3})*(?:\.\d{2})?)"
    
    for match in re.finditer(pattern, llm_output):
        account_id = match.group(1).strip()
        balance_str = match.group(2).replace(",", "").strip()
        
        try:
            credit_balance = float(balance_str)
            result[account_id] = credit_balance
        except ValueError as e:
            logging.warning(f"Could not parse balance: {e}")
    
    return result


def _parse_per_account_accuracy(accuracy_text: str) -> dict[str, dict]:
    """
    Parse [ACCOUNT:<id>] tagged lines from the accuracy output text and
    compute per-account accuracy metrics.

    Returns: {
        "<account_id>": {
            "running_balance": float,
            "system_reported_balance": float,
            "difference": float,
            "accurate": bool,
            "credit_exists": bool,
            "balance_type": str,       # "CREDIT" / "OWED" / "ZERO"
            "is_sign_mismatch": bool,
            "is_zero_mismatch": bool,
            "is_value_mismatch": bool,
            "summary": str
        },
        ...
    }
    """
    per_account: dict[str, dict] = {}
    tolerance = 0.01

    acct_header_pattern = re.compile(r"^BILLING ACCOUNT ID:\s*(.+?)\s*$")
    premiums_pattern = re.compile(r"^\s*Premiums Allocated:\s*\$([-\d,.]+)")
    payments_pattern = re.compile(r"^\s*Payments:\s*\$([-\d,.]+)")
    adjustments_pattern = re.compile(r"^\s*Adjustments:\s*\$([-\d,.]+)")
    system_pattern = re.compile(r"^\s*System-Reported Balance:\s*\$([-\d,.]+)")

    current_account_id = None

    for line in accuracy_text.splitlines():
        header_match = acct_header_pattern.search(line.strip())
        if header_match:
            current_account_id = header_match.group(1).strip()
            per_account.setdefault(current_account_id, {})
            continue

        if not current_account_id:
            continue

        premium_match = premiums_pattern.search(line)
        if premium_match:
            per_account[current_account_id]["total_premiums"] = float(premium_match.group(1).replace(",", ""))
            continue

        payment_match = payments_pattern.search(line)
        if payment_match:
            per_account[current_account_id]["total_payments"] = float(payment_match.group(1).replace(",", ""))
            continue

        adjustment_match = adjustments_pattern.search(line)
        if adjustment_match:
            per_account[current_account_id]["total_adjustments"] = float(adjustment_match.group(1).replace(",", ""))
            continue

        system_match = system_pattern.search(line)
        if system_match:
            per_account[current_account_id]["system_reported_balance"] = float(system_match.group(1).replace(",", ""))
            continue

    for acct_id, data in per_account.items():
        rb = round(
            data.get("total_premiums", 0.0)
            + data.get("total_payments", 0.0)
            + data.get("total_adjustments", 0.0),
            2,
        )
        data["running_balance"] = rb
        data["difference"] = round(abs(rb - data.get("system_reported_balance", 0.0)), 2)

    # Compute accuracy flags for each account
    for acct_id, data in per_account.items():
        rb = data.get("running_balance", 0.0)
        sys_bal = data.get("system_reported_balance", 0.0)
        diff = data.get("difference", abs(rb - sys_bal))

        rb_neg = rb < -tolerance
        rb_pos = rb > tolerance
        rb_zero = abs(rb) <= tolerance

        sys_neg = sys_bal < -tolerance
        sys_pos = sys_bal > tolerance
        sys_zero = abs(sys_bal) <= tolerance

        is_sign_mismatch = False
        is_zero_mismatch = False
        is_value_mismatch = False
        is_accurate = False
        credit_exists = False

        # Same sign
        if (rb_neg and sys_neg) or (rb_pos and sys_pos):
            credit_exists = rb_neg
            is_accurate = diff <= tolerance
            is_value_mismatch = not is_accurate
        elif rb_zero and sys_zero:
            is_accurate = True
        # Sign mismatch
        elif (rb_neg and sys_pos) or (rb_pos and sys_neg):
            is_sign_mismatch = True
            credit_exists = rb_neg
        # Zero mismatch
        else:
            is_zero_mismatch = True
            credit_exists = rb_neg or sys_neg

        # Balance type
        if rb < -tolerance:
            balance_type = "CREDIT"
        elif rb > tolerance:
            balance_type = "OWED"
        else:
            balance_type = "ZERO"

        # Summary
        if is_accurate:
            summary = f"ACCURATE ({acct_id}): ${rb:.2f}"
        elif is_sign_mismatch:
            summary = f"SIGN MISMATCH ({acct_id}): Calc ${rb:.2f} vs System ${sys_bal:.2f}"
        elif is_zero_mismatch:
            summary = f"ZERO MISMATCH ({acct_id}): Calc ${rb:.2f} vs System ${sys_bal:.2f}"
        elif is_value_mismatch:
            summary = f"VALUE MISMATCH ({acct_id}): Calc ${rb:.2f} vs System ${sys_bal:.2f} (Diff: ${diff:.2f})"
        else:
            summary = f"UNKNOWN ({acct_id}): Calc ${rb:.2f} vs System ${sys_bal:.2f}"

        data.update({
            "accurate": is_accurate,
            "credit_exists": credit_exists,
            "balance_type": balance_type,
            "is_sign_mismatch": is_sign_mismatch,
            "is_zero_mismatch": is_zero_mismatch,
            "is_value_mismatch": is_value_mismatch,
            "summary": summary,
        })

    return per_account


def analyze_credit_balance_accuracy(accuracy_text: str, context: str = "billing") -> dict:
    """
    Analyzes accuracy check output and returns structured results.
    Works for ALL balance types and mismatch scenarios.
    
    Args:
        accuracy_text: The accuracy check output text
        context: "billing" (default) or "refund" - determines CASE 9 logic
        
    ACCURACY LOGIC (from check_credit_balance_accuracy):
    - Both negative: credit_exists=True, accurate=(no amount mismatch), sign_mismatch=False
    - Both positive: credit_exists=False, accurate=(no amount mismatch), sign_mismatch=False
    - Both zero: credit_exists=False, accurate=True, sign_mismatch=False
    - Negative vs Positive: sign_mismatch=True, accurate=False
    - Positive vs Negative: sign_mismatch=True, accurate=False
    - One zero, other non-zero: 
        * In REFUND context: if (Positive, Zero) = accurate (both show NO credit)
        * In BILLING context: zero_mismatch=True, accurate=False
    """
    
    # === CHECK IF RUNNING BALANCE IS UNKNOWN ===
    if "Running Balance = None" in accuracy_text or "Running Balance = Unknown" in accuracy_text:
        return {
            "verified": False,
            "accurate": "Unknown",
            "balance_type": "Unknown",
            "credit_exists": "Unknown",
            "running_balance_type": "Unknown",
            "final_running_balance": "Unknown",
            "system_reported_balance": "Unknown",
            "difference": "Unknown",
            "is_sign_mismatch": False,
            "is_zero_mismatch": False,
            "is_value_mismatch": False,
            "summary": "✗ UNKNOWN - Running balance could not be calculated",
            "per_account": {}
        }
    
    # === CHECK IF SYSTEM BALANCE IS INVALID ===
    if "System-reported balance is invalid" in accuracy_text:
        return {
            "verified": False,
            "accurate": "Unknown",
            "balance_type": "Unknown",
            "credit_exists": "Unknown",
            "running_balance_type": "Unknown",
            "final_running_balance": "Unknown",
            "system_reported_balance": "Invalid",
            "difference": "Unknown",
            "is_sign_mismatch": False,
            "is_zero_mismatch": False,
            "is_value_mismatch": False,
            "summary": "✗ UNKNOWN - Invalid system balance",
            "per_account": {}
        }

    lines = accuracy_text.splitlines()

    # Extract calculated balance
    final_balance_line = next((l for l in lines if "Final Calculated Running Balance:" in l), None)
    final_balance = 0.0
    if final_balance_line:
        try:
            balance_str = final_balance_line.split("$")[-1].strip().replace(",", "")
            final_balance = float(balance_str)
        except ValueError:
            pass

    # Extract system balance
    system_balance_line = next((l for l in lines if "System-Reported Balance:" in l), None)
    system_balance = 0.0
    if system_balance_line:
        try:
            balance_str = system_balance_line.split("$")[-1].strip().replace(",", "")
            system_balance = float(balance_str)
        except ValueError:
            pass

    # Extract balance type
    balance_type_line = next((l for l in lines if "Final Calculated Running Balance Type:" in l), None)
    balance_type = "Unknown"
    if balance_type_line:
        balance_type = balance_type_line.split(":")[-1].strip()

    # Extract difference
    difference_line = next((l for l in lines if "Difference:" in l), None)
    difference = 0.0
    if difference_line:
        try:
            diff_str = difference_line.split("$")[-1].strip().replace(",", "")
            difference = float(diff_str)
        except ValueError:
            pass

    tolerance = 0.01

    # === DETERMINE BALANCE SIGNS ===
    final_is_negative = final_balance < -tolerance
    final_is_positive = final_balance > tolerance
    final_is_zero = abs(final_balance) <= tolerance

    system_is_negative = system_balance < -tolerance
    system_is_positive = system_balance > tolerance
    system_is_zero = abs(system_balance) <= tolerance

    # === INITIALIZE MISMATCH FLAGS ===
    is_sign_mismatch = False
    is_zero_mismatch = False
    is_value_mismatch = False
    is_accurate = False
    credit_exists = False
    running_balance_type = "unknown"
    balance_type_result = "Unknown"

    # === CASE 1: BOTH NEGATIVE (Both are credits) ===
    if final_is_negative and system_is_negative:
        credit_exists = True
        running_balance_type = "negative"
        system_balance_type_result = "Credit Balance (Negative)"
        is_sign_mismatch = False
        
        # Accurate only if amounts match (within tolerance)
        if difference <= tolerance:
            is_accurate = True
            is_value_mismatch = False
        else:
            is_accurate = False
            is_value_mismatch = True

    # === CASE 2: BOTH POSITIVE (Member owes) ===
    elif final_is_positive and system_is_positive:
        credit_exists = False
        running_balance_type = "positive"
        system_balance_type_result = "Positive Balance (Overpayment/Liability)"
        is_sign_mismatch = False
        
        # Accurate only if amounts match (within tolerance)
        if difference <= tolerance:
            is_accurate = True
            is_value_mismatch = False
        else:
            is_accurate = False
            is_value_mismatch = True

    # === CASE 3: BOTH ZERO ===
    elif final_is_zero and system_is_zero:
        credit_exists = False
        running_balance_type = "zero"
        system_balance_type_result = "Zero Balance (Fully Paid)"
        is_sign_mismatch = False
        is_accurate = True
        is_value_mismatch = False

    # === CASE 4: FINAL NEGATIVE, SYSTEM POSITIVE (Sign mismatch) ===
    elif final_is_negative and system_is_positive:
        credit_exists = True
        running_balance_type = "negative"
        system_balance_type_result = "Credit Balance (Calculated Running Balance) vs Positive (System Reported Balance)"
        is_sign_mismatch = True
        is_accurate = False
        is_zero_mismatch = False
        is_value_mismatch = False

    # === CASE 5: FINAL POSITIVE, SYSTEM NEGATIVE (Sign mismatch) ===
    elif final_is_positive and system_is_negative:
        credit_exists = False
        running_balance_type = "positive"
        system_balance_type_result = "Positive Balance (Calculated Running Balance) vs Credit (System Reported Balance)"
        is_sign_mismatch = True
        is_accurate = False
        is_zero_mismatch = False
        is_value_mismatch = False

    # === CASE 6: FINAL ZERO, SYSTEM NEGATIVE (Zero mismatch) ===
    elif final_is_zero and system_is_negative:
        credit_exists = True
        running_balance_type = "zero"
        system_balance_type_result = "Calculated Running Balance is Zero vs System Reported Balance indicates Credit"
        is_zero_mismatch = True
        is_sign_mismatch = False
        is_accurate = False
        is_value_mismatch = False

    # === CASE 7: FINAL ZERO, SYSTEM POSITIVE (Zero mismatch) ===
    elif final_is_zero and system_is_positive:
        credit_exists = False
        running_balance_type = "zero"
        system_balance_type_result = "Calculated Running Balance is Zero vs System Reported Balance is Positive"
        is_zero_mismatch = True
        is_sign_mismatch = False
        is_accurate = False
        is_value_mismatch = False

    # === CASE 8: FINAL NEGATIVE, SYSTEM ZERO (Zero mismatch) ===
    elif final_is_negative and system_is_zero:
        credit_exists = True
        running_balance_type = "negative"
        system_balance_type_result = "Calculated Running Balance shows Credit vs System Reported Balance is Zero"
        is_zero_mismatch = True
        is_sign_mismatch = False
        is_accurate = False
        is_value_mismatch = False

    # === CASE 9: FINAL POSITIVE, SYSTEM ZERO ===
    elif final_is_positive and system_is_zero:
        credit_exists = False
        running_balance_type = "positive"
        is_accurate = False
        
        if context == "refund":
            # REFUND API: Both indicate NO credit (accurate)
            system_balance_type_result = "Calculated Running Balance is Positive (No Credit) and System Reported Balance is Zero (No Credit)"
            is_zero_mismatch = False
            is_sign_mismatch = False
            # is_accurate = True
            is_value_mismatch = False
        else:
            # BILLING API: Zero mismatch
            system_balance_type_result = "Calculated Running Balance is Positive vs System Reported Balance is Zero"
            is_zero_mismatch = True
            is_sign_mismatch = False
            # is_accurate = False
            is_value_mismatch = False

    # === BUILD SUMMARY MESSAGE ===
    summary = ""
    if is_accurate:
        summary = f"ACCURATE - Both balances match: ${final_balance:.2f}"
    elif is_sign_mismatch:
        summary = f"SIGN MISMATCH: Calculated ${final_balance:.2f} vs System ${system_balance:.2f}"
    elif is_zero_mismatch:
        # For zero mismatch, show the non-zero value
        if final_is_zero:
            non_zero_value = system_balance
            summary = f"ZERO MISMATCH: Calculated is zero, System is ${non_zero_value:.2f}"
        else:
            non_zero_value = final_balance
            summary = f"ZERO MISMATCH: Calculated is ${non_zero_value:.2f}, System is zero"
    elif is_value_mismatch:
        summary = f"VALUE MISMATCH: Calculated ${final_balance:.2f} vs System ${system_balance:.2f} (Diff: ${difference:.2f})"
    else:
        summary = f"UNKNOWN MISMATCH: Calculated ${final_balance:.2f} vs System ${system_balance:.2f}"

    # === PARSE PER-ACCOUNT ACCURACY ===
    per_account_data = _parse_per_account_accuracy(accuracy_text)

    # === PARSE PER-ACCOUNT ACCURACY ===
    per_account_data = _parse_per_account_accuracy(accuracy_text)

    return {
        "verified": True,
        "accurate": is_accurate,
        "balance_type": system_balance_type_result,
        "credit_exists": credit_exists,
        "running_balance_type": running_balance_type,
        "final_running_balance": final_balance,
        "system_reported_balance": system_balance,
        "difference": round(difference, 2),
        "is_sign_mismatch": is_sign_mismatch,
        "is_zero_mismatch": is_zero_mismatch,
        "is_value_mismatch": is_value_mismatch,
        "summary": summary,
        "per_account": per_account_data
    }

def parse_premium_table_by_coverage_from_sql(premium_table_str):
    """
    Parse SQL query results with COVERAGE_ID.
    Format: COVERAGE_ID | COVERAGE_START_DATE | COVERAGE_END_DATE | GROSS | APTC | CSR | TRIBAL | NET
    Also supports legacy 7-column format (without COVERAGE_ID).
    
    Returns: {
        (start_date_str, end_date_str): {
            "start_date": datetime,
            "end_date": datetime,
            "net_premium": 500.00,
            "coverage_id": "12345",   # included when available
            ...
        },
        ...
    }
    """
    if isinstance(premium_table_str, list):
        premium_table_str = "\n".join(premium_table_str)

    lines = premium_table_str.strip().splitlines()
    
    # Skip header rows and separator lines
    data_lines = [
        line for line in lines 
        if not (
            re.match(r"^\|[-| ]+\|", line)  # markdown separator: |---|---| or |------|
            or "COVERAGE_START_DATE" in line.upper()
            or "COVERAGE START DATE" in line.upper()
            or "COVERAGE ID" in line.upper()
            or "Net Premium" in line
            or line.lower().startswith("| null")
            or not line.strip()
        )
    ]

    coverage_periods = {}

    for line in data_lines:
        parts = [p.strip() for p in line.strip('|').split('|')]

        # 8 columns: COVERAGE_ID, START, END, GROSS, APTC, CSR, TRIBAL, NET
        if len(parts) == 8:
            coverage_id_str, start_date_str, end_date_str, gross_premium_str, aptc, csr, tribal, net_premium = parts
        # 7 columns (legacy): START, END, GROSS, APTC, CSR, TRIBAL, NET
        elif len(parts) == 7:
            coverage_id_str = None
            start_date_str, end_date_str, gross_premium_str, aptc, csr, tribal, net_premium = parts
        else:
            continue

        # Skip if any critical field is empty or looks like a header
        if not start_date_str or not end_date_str or not net_premium:
            logging.warning(f"Skipping incomplete row")
            continue

        try:
            start_date = parse_datetime_flexible(start_date_str)
            end_date = parse_datetime_flexible(end_date_str)

            # Guard against unparseable dates — treat missing end as active (cap at far future)
            if start_date is None:
                logging.warning(f"Skipping row — could not parse start_date: {start_date_str!r}")
                continue
            if end_date is None:
                logging.warning(f"Missing/unparseable end_date {end_date_str!r} — defaulting to 4000-12-31 (active plan)")
                end_date = datetime(4000, 12, 31)

            cleaned_net_premium = net_premium.replace("$", "").replace(",", "").strip()
            premium = float(cleaned_net_premium)
        except Exception as e:
            logging.error(f"Error parsing premium line: -> {e}")
            continue

        # Create unique coverage key
        coverage_key = (start_date_str, end_date_str)
        
        if coverage_key not in coverage_periods:
            entry = {
                "start_date": start_date,
                "end_date": end_date,
                "net_premium": premium,
                "gross_premium": float(gross_premium_str.replace("$", "").replace(",", "").strip()) if gross_premium_str else 0.0,
                "aptc": float(aptc.replace("$", "").replace(",", "").strip()) if aptc else 0.0,
                "csr": float(csr.replace("$", "").replace(",", "").strip()) if csr else 0.0,
                "tribal": float(tribal.replace("$", "").replace(",", "").strip()) if tribal else 0.0
            }
            if coverage_id_str:
                entry["coverage_id"] = coverage_id_str.strip()
            coverage_periods[coverage_key] = entry

    return coverage_periods


def _derive_account_active_months(
    account: dict,
    subgroup_coverage_map: dict | None = None,
    current_month_cutoff: datetime | None = None,
) -> tuple[set[str], float | None]:
    """
    Derive the set of active months (YYYY-MM) and the exact decimal month count
    for a billing account using eligibility coverage start/end dates from
    subgroup_coverage_map.

    The account's subgroup ID is extracted from accountNumber (format:
    XX-GROUP-SUBGROUP-...).  Coverage ranges are expanded month-by-month for
    the set, and summed day-by-day (/ 30.44) for the decimal count.
    Both are capped at current_month_cutoff (or today).

    Returns (active_months_set, decimal_active_months).
    decimal_active_months is None when no coverage data is available.
    """
    active_months: set[str] = set()

    if not subgroup_coverage_map:
        logging.info("[RUNNING_BALANCE][ACTIVE_MONTHS] subgroup_coverage_map is empty — active months set is empty.")
        return active_months, None

    today = datetime.now()
    cutoff = current_month_cutoff or today
    today_date = today.date()

    # Extract subgroup ID from accountNumber: XX-GROUP-SUBGROUP-...
    acct_num = str(account.get("accountNumber") or "")
    parts = acct_num.split("-") if acct_num else []
    subgroup_id = parts[2] if len(parts) > 2 else ""

    if not subgroup_id:
        logging.info(
            "[RUNNING_BALANCE][ACTIVE_MONTHS] Could not extract subgroup from accountNumber '%s' — active months empty.",
            acct_num,
        )
        return active_months, None

    ranges = subgroup_coverage_map.get(subgroup_id, [])
    if not ranges:
        logging.info(
            "[RUNNING_BALANCE][ACTIVE_MONTHS] No coverage ranges found for subgroup '%s' — active months empty.",
            subgroup_id,
        )
        return active_months, None

    total_days = 0
    range_labels: list[str] = []

    for cov_start_str, cov_end_str in ranges:
        try:
            start_d = datetime.strptime(str(cov_start_str)[:10], "%Y-%m-%d").date()

            # Open-ended / far-future / missing end → cap at today
            if not cov_end_str or str(cov_end_str).strip().lower() in ("", "none", "null"):
                end_d = today_date
            else:
                end_d = datetime.strptime(str(cov_end_str)[:10], "%Y-%m-%d").date()
                if end_d >= datetime(4000, 1, 1).date() or end_d > today_date:
                    end_d = today_date

            if end_d < start_d:
                continue

            # Exact day count for decimal
            total_days += (end_d - start_d).days + 1
            range_labels.append(f"{start_d} to {end_d}")

            # Month-by-month walk for the set (snapped to 1st)
            cursor = datetime(start_d.year, start_d.month, 1)
            end_cursor = min(datetime(end_d.year, end_d.month, 1), cutoff.replace(day=1))
            while cursor <= end_cursor:
                active_months.add(cursor.strftime("%Y-%m"))
                if cursor.month == 12:
                    cursor = cursor.replace(year=cursor.year + 1, month=1)
                else:
                    cursor = cursor.replace(month=cursor.month + 1)

        except (ValueError, TypeError) as e:
            logging.warning(
                "[RUNNING_BALANCE][ACTIVE_MONTHS] Error processing coverage range (%s, %s) for subgroup '%s': %s",
                cov_start_str, cov_end_str, subgroup_id, e,
            )
            continue

    decimal_months = round(total_days / 30.44, 1) if total_days > 0 else None

    logging.info(
        "[RUNNING_BALANCE][ACTIVE_MONTHS] subgroup='%s' active_months_count=%d decimal=%.1f ranges=%s",
        subgroup_id, len(active_months), decimal_months or 0.0, range_labels,
    )
    return active_months, decimal_months


# def _build_coverage_premium_by_month(coverage_periods: dict, current_month_cutoff: datetime) -> dict[str, float]:
#     """
#     Expand coverage periods into a dict of {YYYY-MM: total_premium_for_that_month}.
#     Premiums are summed if multiple coverage periods overlap the same month.
#     Only includes months up to current_month_cutoff.
#     """
#     premium_by_month: dict[str, float] = defaultdict(float)
#     for (_start_str, _end_str), cov in coverage_periods.items():
#         start = cov["start_date"].replace(day=1)
#         end = min(cov["end_date"].replace(day=1), current_month_cutoff)
#         current = start
#         while current <= end:
#             premium_by_month[current.strftime("%Y-%m")] += cov["net_premium"]
#             if current.month == 12:
#                 current = current.replace(year=current.year + 1, month=1)
#             else:
#                 current = current.replace(month=current.month + 1)
#     return dict(premium_by_month)


async def check_credit_balance_accuracy_by_coverage_sql(
    user_id: str,
    smart_note_id: str,
    billing_data: dict,
    reported_credit_balances: dict[str, float],
    premium_data: str,
    subgroup_coverage_map: dict[str, list] | None = None
) -> str:
    """
    Calculates running balance **per billing account**.

    Premium allocation:
        For each coverage month, assign the month premium to exactly ONE
        billing account (no split).
        - Prefer an account with activity in that same month.
        - If no same-month activity, assign to corresponding subgroup coverage.
        - If multiple accounts share subgroup coverage, choose by nearest
            activity month among those subgroup-matching accounts.
        - If no subgroup match, fallback to first account as last resort.
        
        Premium cutoff logic:
        - Defaults to current month
        - Bills are typically generated 6th-11th of each month for the NEXT month
        - If invoice exists in current month dated ≥6th, extends to include next month
        - Example: On July 27 with invoice dated July 6 → includes both July and August
        - Example: On July 5 with invoice → includes only July and earlier months
        - If invoice exists in a future month, extends to that month

    Payments & adjustments:
        Already associated with accounts — extracted per-account from billing data.
        Items before RUNNING_BALANCE_START are summed into an initial balance.

    Output:
        Per-account running-balance tables followed by a consolidated total.
        Format remains compatible with analyze_credit_balance_accuracy().
    """
    logging.info("[RUNNING_BALANCE][START] ========== RUNNING BALANCE CALCULATION STARTING ==========")
    logging.info("[RUNNING_BALANCE][START] user_id=%s smart_note_id=%s", user_id, smart_note_id)

    # ------------------------------------------------------------------
    # 0. Load system-reported balances
    # ------------------------------------------------------------------
    system_reported_balances = {}
    try:
        system_reported_balances = load_from_blob(
            user_id=user_id,
            smart_note_id=smart_note_id,
            blob_prefix="case360_smartnote_memory/current_balances_cache"
        )
        if not system_reported_balances:
            system_reported_balances = reported_credit_balances
    except Exception as e:
        logging.warning(f"Could not load balances from blob: {e}")
        system_reported_balances = reported_credit_balances

    # ------------------------------------------------------------------
    # 1. Parse coverage premiums & billing accounts
    # ------------------------------------------------------------------
    coverage_periods = parse_premium_table_by_coverage_from_sql(premium_data)
    billing_accounts = billing_data.get("subscriber", {}).get("billingAccounts", [])

    if not billing_accounts:
        logging.warning("No billing accounts found")
        results = []
        results.append(f"\n{'='*70}")
        results.append(f"CONSOLIDATED BILLING SUMMARY (ALL COVERAGE PERIODS)")
        results.append(f"{'='*70}\n")
        results.append("Error: No billing accounts found.")
        results.append(f"\nFinal Calculated Running Balance: Unknown")
        results.append(f"Running Balance = Unknown")
        results.append(f"{'='*70}\n")
        return "\n".join(results)

    if not coverage_periods:
        logging.warning("No coverage periods found in premium data")
        results = []
        results.append(f"\n{'='*70}")
        results.append(f"CONSOLIDATED BILLING SUMMARY (ALL COVERAGE PERIODS)")
        results.append(f"{'='*70}\n")
        results.append("Error: No coverage periods found in premium data.")
        results.append(f"\nFinal Calculated Running Balance: Unknown")
        results.append(f"Running Balance = Unknown")
        results.append(f"{'='*70}\n")
        return "\n".join(results)

    now = datetime.now()
    current_month_cutoff = now.replace(day=1)
    current_month_str = now.strftime("%Y-%m")
    
    # Start with current month as the default cutoff
    # The _resolve_premium_month_cutoff_from_billing_data function will extend this
    # to include next month ONLY if invoice periods for next month already exist
    # (bills are typically generated between 6th-11th of each month)
    premium_month_cutoff = _resolve_premium_month_cutoff_from_billing_data(
        billing_data=billing_data,
        default_cutoff=current_month_cutoff,
    )
    premium_month_cutoff_str = premium_month_cutoff.strftime("%Y-%m")

    logging.info(
        "[RUNNING_BALANCE][PREMIUM_CUTOFF] current_month=%s final_premium_cutoff=%s (extended=%s)",
        current_month_str,
        premium_month_cutoff_str,
        premium_month_cutoff > current_month_cutoff,
    )

    # ------------------------------------------------------------------
    # 2. Extract payments & adjustments PER ACCOUNT
    #    Items before RUNNING_BALANCE_START go into initial_balance.
    # ------------------------------------------------------------------
    # {account_id: {month: total_amount}}
    payments_by_account: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    adjustments_by_account: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    # {account_id: float}  — sum of all payments/adjustments before RUNNING_BALANCE_START
    pre_period_balance: dict[str, float] = defaultdict(float)
    account_active_months: dict[str, set[str]] = {}
    account_active_months_decimal: dict[str, float | None] = {}
    account_ids_ordered: list[str] = []  # preserve original order
    processed_payment_ids: dict[str, set] = defaultdict(set)
    processed_adj_ids: dict[str, set] = defaultdict(set)

    for account in billing_accounts:
        account_id = str(
            account.get("ormbAccountId")
            or account.get("accountId")
            or account.get("id")
            or "UNKNOWN_ACCOUNT"
        )
        if account_id not in account_active_months:
            account_ids_ordered.append(account_id)

        # Derive active months for this account from eligibility coverage dates (via subgroup_coverage_map)
        _am_set, _am_decimal = _derive_account_active_months(account, subgroup_coverage_map, premium_month_cutoff)
        account_active_months[account_id] = _am_set
        account_active_months_decimal[account_id] = _am_decimal

        summary = account.get("accountFTSummary") or {}
        if not isinstance(summary, dict):
            summary = {}

        # --- Payments ---
        payment_tenders = summary.get("paymentTenders") or []
        if isinstance(payment_tenders, list):
            for idx, payment in enumerate(payment_tenders):
                # Apply same filters as Payment Details table for consistency
                if (payment.get("paymentTenderType") or "").strip().upper() == "OAPY":
                    continue
                # Filter cancelled payments: use safe_str to handle whitespace-only codes correctly
                # Matches SQL logic: (CAN_RSN_CD = '    ' OR LENGTH(TRIM(CAN_RSN_CD)) = 0 OR CAN_RSN_CD IS NULL)
                cancel_reason = safe_str(payment.get("cancelReasonCode"))
                if cancel_reason:
                    continue
                try:
                    date_str = payment.get("paymentTxnDate") or payment.get("paymentPostDate")
                    amount = float(payment.get("paymentAmount", 0.0))
                    # # Dedup key: combine tender-id + txnSortDate + amount
                    # # to avoid collisions when two distinct payments share
                    # # the same tender-id or the same txnSortDate.
                    # tender_id = payment.get("paymentTenderId") or ""
                    # txn_sort  = payment.get("txnSortDate") or ""
                    # payment_id = f"{tender_id}_{txn_sort}_{amount}" if tender_id else f"{date_str}_{amount}_{txn_sort}_{idx}"

                    # if payment_id not in processed_payment_ids[account_id]:
                    if date_str:
                        payment_dt = parse_datetime_flexible(date_str)
                        month = payment_dt.strftime("%Y-%m")
                        if month < RUNNING_BALANCE_START:
                            # Pre-period: roll into initial balance
                            pre_period_balance[account_id] += amount
                            logging.info(
                                "[RUNNING_BALANCE][PRE_PERIOD_PAYMENT] month=%s amount=%.2f",
                                month, amount,
                            )
                        elif month <= current_month_str:
                            payments_by_account[account_id][month] += amount
                        # processed_payment_ids[account_id].add(payment_id)
                    else:
                        logging.warning(
                            "[RUNNING_BALANCE][PAYMENT_SKIPPED] reason=missing_date",
                        )
                except Exception as e:
                    logging.warning(
                        "[RUNNING_BALANCE][PAYMENT_SKIPPED] reason=parse_error err=%s",
                        e,
                    )

        # --- Adjustments ---
        adjustments = summary.get("adjustments") or []
        if isinstance(adjustments, list):
            for adj in adjustments:
                if (adj.get("adjustmentType") or "").strip().upper() == "OAPY":
                    continue
                # Filter cancelled adjustments: use safe_str to handle whitespace-only codes correctly
                # Matches SQL logic: (CAN_RSN_CD = '    ' OR LENGTH(TRIM(CAN_RSN_CD)) = 0 OR CAN_RSN_CD IS NULL)
                cancel_reason = safe_str(adj.get("cancelReasonCode"))
                if cancel_reason:
                    continue
                try:
                    date_str = adj.get("adjustmentTransactionDate")
                    amount = float(adj.get("adjustmentAmt", 0.0))
                    # adj_id = adj.get("adjustmentId") or f"{date_str}_{amount}"

                    # if adj_id not in processed_adj_ids[account_id]:
                    if date_str:
                        adj_dt = parse_datetime_flexible(date_str)
                        month = adj_dt.strftime("%Y-%m")
                        if month < RUNNING_BALANCE_START:
                            # Pre-period: roll into initial balance
                            pre_period_balance[account_id] += amount
                            logging.info(
                                "[RUNNING_BALANCE][PRE_PERIOD_ADJUSTMENT] month=%s amount=%.2f",
                                month, amount,
                            )
                        elif month <= current_month_str:
                            adjustments_by_account[account_id][month] += amount
                        # processed_adj_ids[account_id].add(adj_id)
                    else:
                        logging.warning(
                            "[RUNNING_BALANCE][ADJUSTMENT_SKIPPED] reason=missing_date",
                        )
                except Exception as e:
                    logging.warning(
                        "[RUNNING_BALANCE][ADJUSTMENT_SKIPPED] reason=parse_error err=%s",
                        e,
                    )

    # ------------------------------------------------------------------
    # 3. Build coverage premium by month (global, from RUNNING_BALANCE_START)
    #    and constrain to months where coverage is actually active.
    # ------------------------------------------------------------------
    premium_by_month = _build_coverage_premium_by_month(coverage_periods, premium_month_cutoff)
    active_coverage_months = _build_active_coverage_months_from_subgroup_map(
        subgroup_coverage_map,
        current_month_cutoff=premium_month_cutoff,
    )

    if active_coverage_months:
        original_premium_months = set(premium_by_month.keys())
        premium_by_month = {
            month: amount
            for month, amount in premium_by_month.items()
            if month in active_coverage_months
        }
        excluded_months = sorted(original_premium_months - set(premium_by_month.keys()))
        if excluded_months:
            logging.info(
                "[RUNNING_BALANCE][PREMIUM_MONTHS_EXCLUDED_NO_ACTIVE_COVERAGE] months=%s",
                excluded_months,
            )

    # Build coverage details for output
    sorted_periods = sorted(coverage_periods.items(), key=lambda x: x[1]["start_date"])
    coverage_details = []
    for (_s, _e), cov in sorted_periods:
        detail = {
            "period": f"{cov['start_date'].date()} to {cov['end_date'].date()}",
            "net_premium": cov["net_premium"],
        }
        if "coverage_id" in cov:
            detail["coverage_id"] = cov["coverage_id"]
        coverage_details.append(detail)

    # ------------------------------------------------------------------
    # 3b. Build account_id → subgroup_ids mapping from accountNumber
    #     accountNumber format: "X-GROUP-SUBGROUP"
    #     A single ormbAccountId may span multiple subgroups (e.g. mid-year
    #     subgroup change); collect ALL of them so coverage checks use the
    #     correct per-account subgroup set rather than a global union.
    # ------------------------------------------------------------------
    account_subgroups: dict[str, set[str]] = defaultdict(set)  # {account_id: {subgroup_id, ...}}
    for account in billing_accounts:
        acct_id = str(
            account.get("ormbAccountId")
            or account.get("accountId")
            or account.get("id")
            or ""
        )
        acct_num = str(account.get("accountNumber") or "")
        parts = acct_num.split("-") if acct_num else []
        sg_id = parts[2] if len(parts) > 2 else ""
        if acct_id and sg_id:
            account_subgroups[acct_id].add(sg_id)
    # Keep a convenience single-value alias for callers that only need one
    account_subgroup: dict[str, str] = {
        acct_id: next(iter(sgs))
        for acct_id, sgs in account_subgroups.items()
        if sgs
    }

    def _subgroup_has_coverage_in_month(subgroup_id: str, month_str: str) -> bool:
        """Check if a subgroup has active coverage in the given YYYY-MM month."""
        if not subgroup_coverage_map or not subgroup_id:
            return False
        ranges = subgroup_coverage_map.get(subgroup_id, [])
        for cov_start_str, cov_end_str in ranges:
            try:
                cov_start = datetime.strptime(cov_start_str[:10], "%Y-%m-%d").replace(day=1)
                cov_end = datetime.strptime(cov_end_str[:10], "%Y-%m-%d").replace(day=1)
                month_dt = datetime.strptime(month_str, "%Y-%m").replace(day=1)
                if cov_start <= month_dt <= cov_end:
                    return True
            except (ValueError, TypeError):
                continue
        return False

    def _account_has_coverage_in_month(account_id: str, month_str: str) -> bool:
        """
        Check if ANY of the subgroups associated with this account has coverage
        in the given YYYY-MM month.  Uses account_subgroups so that accounts
        which spanned multiple subgroups (e.g. mid-year change) are handled
        correctly rather than only checking one arbitrarily chosen subgroup.
        """
        for sg in account_subgroups.get(account_id, set()):
            if _subgroup_has_coverage_in_month(sg, month_str):
                return True
        return False

    def _active_coverage_months_for_account(account_id: str) -> set[str]:
        """
        Return the set of YYYY-MM months where this specific account has
        coverage, derived from subgroup_coverage_map for only its own
        subgroup(s).  This is used to constrain the 'Active Months' display
        so it reflects subgroup-level coverage rather than the global union.
        """
        months: set[str] = set()
        for sg in account_subgroups.get(account_id, set()):
            for cov_start_str, cov_end_str in subgroup_coverage_map.get(sg, []):
                try:
                    cov_start = datetime.strptime(cov_start_str[:10], "%Y-%m-%d").replace(day=1)
                    cov_end = min(
                        datetime.strptime(cov_end_str[:10], "%Y-%m-%d").replace(day=1),
                        premium_month_cutoff,
                    )
                    cur = cov_start
                    while cur <= cov_end:
                        months.add(cur.strftime("%Y-%m"))
                        # advance one month
                        if cur.month == 12:
                            cur = cur.replace(year=cur.year + 1, month=1)
                        else:
                            cur = cur.replace(month=cur.month + 1)
                except (ValueError, TypeError):
                    continue
        return months

    # ------------------------------------------------------------------
    # 4. Allocate premiums to accounts per month
    #    IMPORTANT: For each month, allocate the month premium to ONE account.
    #    Priority:
    #      1) Same-month payment/adjustment activity
    #      2) Subgroup coverage match
    #      3) If multiple subgroup matches, nearest activity month
    #      4) First account (last resort)
    # ------------------------------------------------------------------
    premiums_by_account: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    unallocated_premium_months: list[str] = []
    last_resort_fallback_months: set[str] = set()
    last_resort_fallback_assignments: list[dict[str, str | float]] = []

    # Precompute activity months and magnitudes to support deterministic routing.
    # month_to_activity_abs[account_id][month] = abs(payments + adjustments in month)
    month_to_activity_abs: dict[str, dict[str, float]] = defaultdict(dict)
    activity_months_by_account: dict[str, list[str]] = {}
    for aid in account_ids_ordered:
        payment_months = payments_by_account.get(aid, {})
        adjustment_months = adjustments_by_account.get(aid, {})
        months = sorted(set(payment_months.keys()) | set(adjustment_months.keys()))
        activity_months_by_account[aid] = months
        for m in months:
            val = abs(payment_months.get(m, 0.0) + adjustment_months.get(m, 0.0))
            month_to_activity_abs[aid][m] = val

    def _month_to_ordinal(month_str: str) -> int:
        y, m = month_str.split("-")
        return int(y) * 12 + int(m)

    def _pick_account_for_month(month: str) -> str | None:
        # 1) Same-month activity: choose account with strongest activity;
        # tie-break by account order.
        same_month_accounts = [
            aid for aid in account_ids_ordered
            if month in activity_months_by_account.get(aid, [])
        ]
        if same_month_accounts:
            return max(
                same_month_accounts,
                key=lambda aid: (
                    month_to_activity_abs.get(aid, {}).get(month, 0.0),
                    -account_ids_ordered.index(aid),
                ),
            )

        # 2) Subgroup coverage fallback (single account, no split)
        accounts_with_coverage = [
            aid for aid in account_ids_ordered
            if _account_has_coverage_in_month(aid, month)
        ]
        if accounts_with_coverage:
            if len(accounts_with_coverage) == 1:
                return accounts_with_coverage[0]

            # 3) Multiple subgroup matches: nearest-activity routing within
            # subgroup-matching accounts only.
            target_ord = _month_to_ordinal(month)
            best: tuple[int, int, int, str] | None = None
            for aid in accounts_with_coverage:
                activity_months = activity_months_by_account.get(aid, [])
                if not activity_months:
                    continue
                local_best: tuple[int, int] | None = None  # (distance, direction_priority)
                for am in activity_months:
                    am_ord = _month_to_ordinal(am)
                    distance = abs(am_ord - target_ord)
                    # 0 => prefer prior/same activity month; 1 => future month
                    direction_priority = 0 if am_ord <= target_ord else 1
                    candidate = (distance, direction_priority)
                    if local_best is None or candidate < local_best:
                        local_best = candidate
                if local_best is None:
                    continue
                distance, direction_priority = local_best
                rank = (distance, direction_priority, account_ids_ordered.index(aid), aid)
                if best is None or rank < best:
                    best = rank
            if best:
                return best[3]

            # No activity at all among subgroup matches -> deterministic first
            return accounts_with_coverage[0]

        # 4) Last resort
        if account_ids_ordered:
            last_resort_fallback_months.add(month)
            return account_ids_ordered[0]
        return None

    for month, total_premium in premium_by_month.items():
        if month > premium_month_cutoff_str:
            continue
        target_account = _pick_account_for_month(month)
        if target_account:
            premiums_by_account[target_account][month] += total_premium
            if month in last_resort_fallback_months:
                last_resort_fallback_assignments.append(
                    {
                        "month": month,
                        "account_id": target_account,
                        "premium": round(total_premium, 2),
                    }
                )
        else:
            unallocated_premium_months.append(month)
            logging.warning(
                "[RUNNING_BALANCE][PREMIUM_UNALLOCATED] month=%s premium=%.2f reason=no_accounts",
                month, total_premium,
            )

    # Invariant checks:
    # 1) each month premium is allocated to at most one account
    # 2) total allocated for month equals source premium for that month
    for month, source_premium in premium_by_month.items():
        if month > premium_month_cutoff_str:
            continue

        allocated_accounts = [
            aid for aid in account_ids_ordered
            if abs(premiums_by_account.get(aid, {}).get(month, 0.0)) > 0.005
        ]
        allocated_total = sum(
            premiums_by_account.get(aid, {}).get(month, 0.0)
            for aid in account_ids_ordered
        )

        if len(allocated_accounts) > 1:
            logging.error(
                "[RUNNING_BALANCE][PREMIUM_DUPLICATE_ASSIGNMENT] month=%s source=%.2f accounts=%s",
                month,
                source_premium,
                allocated_accounts,
            )

        if abs(allocated_total - source_premium) > 0.01:
            logging.error(
                "[RUNNING_BALANCE][PREMIUM_ALLOCATION_MISMATCH] month=%s source=%.2f allocated=%.2f",
                month,
                source_premium,
                allocated_total,
            )

    if unallocated_premium_months:
        logging.warning(
            "[RUNNING_BALANCE] Unallocated premium months: %s", unallocated_premium_months
        )

    # ------------------------------------------------------------------
    # 5. Calculate running balance PER ACCOUNT
    #    Pass pre-period sum as initial_balance.
    # ------------------------------------------------------------------
    per_account_results: dict[str, dict] = {}

    for account_id in account_ids_ordered:
        acct_payments = dict(payments_by_account.get(account_id, {}))
        acct_adjustments = dict(adjustments_by_account.get(account_id, {}))
        acct_premiums = dict(premiums_by_account.get(account_id, {}))
        acct_initial = pre_period_balance.get(account_id, 0.0)

        rb_result, final_rb = calculate_running_balance(
            monthly_payments=acct_payments,
            monthly_adjustments=acct_adjustments,
            monthly_premiums=acct_premiums,
            initial_balance=acct_initial,
        )
        per_account_results[account_id] = {
            "running_balance_result": rb_result,
            "final_balance": final_rb,
            "total_premiums": sum(acct_premiums.values()),
            "total_payments": sum(acct_payments.values()),
            "total_adjustments": sum(acct_adjustments.values()),
            "pre_period_balance": acct_initial,
        }

    # ------------------------------------------------------------------
    # 6. Consolidated totals
    # ------------------------------------------------------------------
    final_total_balance = sum(r["final_balance"] for r in per_account_results.values())
    total_premiums = sum(r["total_premiums"] for r in per_account_results.values())
    total_payments = sum(r["total_payments"] for r in per_account_results.values())
    total_adjustments = sum(r["total_adjustments"] for r in per_account_results.values())
    total_pre_period = sum(r["pre_period_balance"] for r in per_account_results.values())

    # ------------------------------------------------------------------
    # 7. System-reported balance
    # ------------------------------------------------------------------
    system_balance = 0.0
    if system_reported_balances:
        system_balance = sum(system_reported_balances.values())

    difference = abs(final_total_balance - system_balance)
    tolerance = 0.01

    # ------------------------------------------------------------------
    # 8. Format output — per-account tables then consolidated
    # ------------------------------------------------------------------
    def format_balance_table(balance_result: dict) -> str:
        rows = []
        rows.append("| Month | Premium | Payment | Adjustment | Running Balance |")
        rows.append("|---|---:|---:|---:|---:|")
        for month, data in sorted(balance_result.items()):
            premium = f"${data.get('premium', 0.0):.2f}"
            payment = f"${data.get('payment', 0.0):.2f}"
            adjustment = f"${data.get('adjustment', 0.0):.2f}"
            balance = f"${data.get('running_balance', 0.0):.2f}"
            rows.append(f"| {month} | {premium} | {payment} | {adjustment} | {balance} |")
        return "\n".join(rows)

    results = []
    results.append("## Running Balance Summary")
    results.append(f"_Running balance calculated from {RUNNING_BALANCE_START} onward._")
    results.append("")

    results.append("#### Coverage Periods")
    for detail in coverage_details:
        cov_id_label = f" (Coverage ID: {detail['coverage_id']})" if "coverage_id" in detail else ""
        results.append(f"- {detail['period']} - Monthly Premium: ${detail['net_premium']:.2f}{cov_id_label}")
    results.append("")

    # Total summary
    results.append("#### Summary")
    if abs(total_pre_period) > 0.005:
        results.append(f"- **Pre-{RUNNING_BALANCE_START} Balance (Payments + Adjustments):** ${total_pre_period:.2f}")
    results.append(f"- **Total Premiums Charged (from {RUNNING_BALANCE_START}):** ${total_premiums:.2f}")
    results.append(f"- **Total Payments Received (from {RUNNING_BALANCE_START}):** ${total_payments:.2f}")
    results.append(f"- **Total Adjustments (from {RUNNING_BALANCE_START}):** ${total_adjustments:.2f}")
    results.append(f"- **Billing Accounts:** {len(account_ids_ordered)}")
    results.append("")

    if last_resort_fallback_assignments:
        fallback_month_list = ", ".join(
            sorted({str(item["month"]) for item in last_resort_fallback_assignments})
        )
        fallback_account_list = ", ".join(
            sorted({str(item["account_id"]) for item in last_resort_fallback_assignments})
        )
        results.append("#### ⚠️ Data Quality Warning")
        results.append(
            "- First-available-account fallback was used for premium allocation in one or more months "
            f"({fallback_month_list})."
        )
        results.append(
            "- Due to issues with the available data, the premium allocation might be multiplied in "
            "the consolidated summary and could result in incorrect calculations."
        )
        results.append(f"- Fallback account(s): {fallback_account_list}")
        results.append("")

    # --- Per-account sections ---
    for account_id in account_ids_ordered:
        acct = per_account_results[account_id]

        acct_rb = acct["running_balance_result"]
        acct_final = acct["final_balance"]
        acct_initial = acct["pre_period_balance"]
        acct_system = 0.0
        if system_reported_balances:
            acct_system = system_reported_balances.get(account_id, 0.0)

        results.append(f"#### Billing Account {account_id}")
        if abs(acct_initial) > 0.005:
            results.append(f"- **Pre-{RUNNING_BALANCE_START} Balance (carried forward):** ${acct_initial:.2f}")
        raw_active = account_active_months.get(account_id, set())
        # Constrain to coverage months for THIS account's own subgroup(s) only,
        # so that a late payment or adjustment posted under a different subgroup
        # doesn't inflate the count, and months from other accounts' subgroups
        # are never included.
        acct_coverage_months = _active_coverage_months_for_account(account_id)
        
        raw_active_sorted = sorted(raw_active)
        acct_coverage_sorted = sorted(acct_coverage_months) if acct_coverage_months else []
        active_coverage_sorted = sorted(active_coverage_months) if active_coverage_months else []
        
        logging.info(
            "[RUNNING_BALANCE][ACTIVE_MONTHS_RAW] account_id=%s raw_active_months=%s (count=%d)",
            account_id, raw_active_sorted, len(raw_active)
        )
        logging.info(
            "[RUNNING_BALANCE][ACTIVE_MONTHS_ACCT_COVERAGE] account_id=%s acct_coverage_months=%s (count=%d)",
            account_id, acct_coverage_sorted, len(acct_coverage_months)
        )
        logging.info(
            "[RUNNING_BALANCE][ACTIVE_MONTHS_GLOBAL_COVERAGE] account_id=%s active_coverage_months=%s (count=%d)",
            account_id, active_coverage_sorted, len(active_coverage_months)
        )
        
        # if acct_coverage_months:
        #     display_active_months = raw_active & acct_coverage_months
        #     excluded_from_raw = raw_active - acct_coverage_months
        #     excluded_sorted = sorted(excluded_from_raw) if excluded_from_raw else []
        #     display_sorted = sorted(display_active_months) if display_active_months else []
        #     logging.info(
        #         "[RUNNING_BALANCE][ACTIVE_MONTHS_POST_FILTER_ACCT] account_id=%s "
        #         "display_active=%s (count=%d) | excluded_from_raw=%s",
        #         account_id, display_sorted, len(display_active_months), excluded_sorted)
        # elif active_coverage_months:
        #     # Fallback: no subgroup mapping for this account — use global set
        #     display_active_months = raw_active & active_coverage_months
        #     excluded_from_raw = raw_active - active_coverage_months
        #     excluded_sorted = sorted(excluded_from_raw) if excluded_from_raw else []
        #     display_sorted = sorted(display_active_months) if display_active_months else []
        #     logging.info(
        #         "[RUNNING_BALANCE][ACTIVE_MONTHS_POST_FILTER_GLOBAL] account_id=%s "
        #         "display_active=%s (count=%d) | excluded_from_raw=%s (using global coverage fallback)",
        #         account_id, display_sorted, len(display_active_months), excluded_sorted)
        # else:
        #     display_active_months = raw_active
        #     display_sorted = sorted(display_active_months) if display_active_months else []
        #     logging.info(
        #         "[RUNNING_BALANCE][ACTIVE_MONTHS_NO_COVERAGE_INFO] account_id=%s "
        #         "display_active=%s (count=%d) (no coverage constraints available)",
        #         account_id, display_sorted, len(display_active_months))
        
        # Use pre-computed active months (set + decimal) from eligibility coverage dates
        decimal_active_months = account_active_months_decimal.get(account_id)
        active_months_display = f"{decimal_active_months}" if decimal_active_months is not None else str(len(account_active_months.get(account_id, set())))
        #results.append(f"- **Active Months:** {active_months_display} — calculated from plan information")
        results.append(f"- **Premiums Allocated:** ${acct['total_premiums']:.2f}")
        results.append(f"- **Payments:** ${acct['total_payments']:.2f}")
        results.append(f"- **Adjustments:** ${acct['total_adjustments']:.2f}")
        results.append("")

        if acct_rb:
            results.append(format_balance_table(acct_rb))
        else:
            results.append("No transactions for this account.")
        results.append("")

    # --- Consolidated running balance table ---
    consolidated_monthly: dict[str, dict] = defaultdict(lambda: {
        "premium": 0.0, "payment": 0.0, "adjustment": 0.0
    })
    for account_id in account_ids_ordered:
        for month, data in per_account_results[account_id]["running_balance_result"].items():
            consolidated_monthly[month]["premium"] += data.get("premium", 0.0)
            consolidated_monthly[month]["payment"] += data.get("payment", 0.0)
            consolidated_monthly[month]["adjustment"] += data.get("adjustment", 0.0)

    # Recalculate consolidated running balance from summed monthly figures
    consolidated_rb = {}
    running = total_pre_period  # start with pre-period balance
    for month in sorted(consolidated_monthly.keys()):
        d = consolidated_monthly[month]
        running += d["premium"] + d["payment"] + d["adjustment"]
        consolidated_rb[month] = {
            "premium": d["premium"],
            "payment": d["payment"],
            "adjustment": d["adjustment"],
            "running_balance": round(running, 2),
        }

    if len(account_ids_ordered) > 1:
        results.append("#### Consolidated Running Balance")
        if abs(total_pre_period) > 0.005:
            results.append(f"_Starting balance (pre-{RUNNING_BALANCE_START}): ${total_pre_period:.2f}_")
        results.append("")
        if consolidated_rb:
            results.append(format_balance_table(consolidated_rb))
        results.append("")

    # ------------------------------------------------------------------
    # 9. Critical fields for analyze_credit_balance_accuracy()
    # ------------------------------------------------------------------
    if final_total_balance < 0:
        balance_type_str = "CREDIT (Member has overpaid)"
    elif final_total_balance > 0:
        balance_type_str = "OWED (Member owes)"
    else:
        balance_type_str = "ZERO (Balanced)"

    is_accurate = abs(difference) <= tolerance
    accuracy_status = "Accurate" if is_accurate else "Inaccurate"

    results.append("#### Final Balance Check")
    results.append(f"- **Final Calculated Running Balance:** ${final_total_balance:.2f}")
    results.append(f"- **Final Calculated Running Balance Type:** {balance_type_str}")
    results.append(f"- **System-Reported Balance:** ${system_balance:.2f}")
    results.append(
        f"- **System-Reported Balance Type:** "
        f"{('CREDIT' if system_balance < 0 else 'OWED' if system_balance > 0 else 'ZERO')}"
    )
    results.append(f"- **Difference:** ${difference:.2f}")
    results.append(f"- **Accuracy:** {accuracy_status}")

    if not is_accurate:
        if (final_total_balance < 0 and system_balance > 0) or (final_total_balance > 0 and system_balance < 0):
            results.append(f"- **Mismatch Type:** Sign Mismatch")
        elif (abs(final_total_balance) < 0.01 and abs(system_balance) >= 0.01) or (
            abs(final_total_balance) >= 0.01 and abs(system_balance) < 0.01
        ):
            results.append(f"- **Mismatch Type:** Zero Mismatch")
        else:
            results.append(f"- **Mismatch Type:** Value Mismatch")

    results.append("")

    return "\n".join(results)

# async def check_credit_balance_accuracy_by_coverage_sql(
#     user_id: str,
#     smart_note_id: str,
#     billing_data: dict,
#     reported_credit_balances: dict[str, float],
#     premium_data: str
# ) -> str:
#     """
#     Calculates running balance **per billing account**.

#     Premium allocation:
#         For each coverage month, the monthly premium is split evenly across
#         all accounts that are active in that month.

#     Payments & adjustments:
#         Already associated with accounts — extracted per-account from billing data.

#     Output:
#         Per-account running-balance tables followed by a consolidated total.
#         Format remains compatible with analyze_credit_balance_accuracy().
#     """

#     # ------------------------------------------------------------------
#     # 0. Load system-reported balances
#     # ------------------------------------------------------------------
#     system_reported_balances = {}
#     try:
#         system_reported_balances = load_from_blob(
#             user_id=user_id,
#             smart_note_id=smart_note_id,
#             blob_prefix="case360_smartnote_memory/current_balances_cache"
#         )
#         if not system_reported_balances:
#             system_reported_balances = reported_credit_balances
#     except Exception as e:
#         logging.warning(f"Could not load balances from blob: {e}")
#         system_reported_balances = reported_credit_balances

#     # ------------------------------------------------------------------
#     # 1. Parse coverage premiums & billing accounts
#     # ------------------------------------------------------------------
#     coverage_periods = parse_premium_table_by_coverage_from_sql(premium_data)
#     billing_accounts = billing_data.get("subscriber", {}).get("billingAccounts", [])

#     if not billing_accounts:
#         logging.warning("No billing accounts found")
#         results = []
#         results.append(f"\n{'='*70}")
#         results.append(f"CONSOLIDATED BILLING SUMMARY (ALL COVERAGE PERIODS)")
#         results.append(f"{'='*70}\n")
#         results.append("Error: No billing accounts found.")
#         results.append(f"\nFinal Calculated Running Balance: Unknown")
#         results.append(f"Running Balance = Unknown")
#         results.append(f"{'='*70}\n")
#         return "\n".join(results)

#     if not coverage_periods:
#         logging.warning("No coverage periods found in premium data")
#         results = []
#         results.append(f"\n{'='*70}")
#         results.append(f"CONSOLIDATED BILLING SUMMARY (ALL COVERAGE PERIODS)")
#         results.append(f"{'='*70}\n")
#         results.append("Error: No coverage periods found in premium data.")
#         results.append(f"\nFinal Calculated Running Balance: Unknown")
#         results.append(f"Running Balance = Unknown")
#         results.append(f"{'='*70}\n")
#         return "\n".join(results)

#     now = datetime.now()
#     current_month_cutoff = now.replace(day=1)
#     current_month_str = now.strftime("%Y-%m")

#     # ------------------------------------------------------------------
#     # 2. Extract payments & adjustments PER ACCOUNT
#     # ------------------------------------------------------------------
#     # {account_id: {month: total_amount}}
#     payments_by_account: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
#     adjustments_by_account: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
#     account_active_months: dict[str, set[str]] = {}
#     account_ids_ordered: list[str] = []  # preserve original order
#     processed_payment_ids: dict[str, set] = defaultdict(set)
#     processed_adj_ids: dict[str, set] = defaultdict(set)

#     for account in billing_accounts:
#         account_id = str(
#             account.get("ormbAccountId")
#             or account.get("accountId")
#             or account.get("id")
#             or "UNKNOWN_ACCOUNT"
#         )
#         if account_id not in account_active_months:
#             account_ids_ordered.append(account_id)

#         # Derive active months for this account
#         account_active_months[account_id] = _derive_account_active_months(account)

#         summary = account.get("accountFTSummary") or {}
#         if not isinstance(summary, dict):
#             summary = {}


#         # --- Payments ---
#         payment_tenders = summary.get("paymentTenders") or []
#         if isinstance(payment_tenders, list):
#             for payment in payment_tenders:
#                 if (payment.get("paymentTenderType") or "").strip().upper() == "OAPY":
#                     continue
#                 try:
#                     date_str = payment.get("paymentTxnDate") or payment.get("paymentPostDate")
#                     amount = float(payment.get("paymentAmount", 0.0))
#                     # Dedup key: prefer paymentTenderId (unique SQL transaction
#                     # ID after enrichment).  When still on raw DI data the
#                     # tender-id is shared across BSC-rebook entries, so append
#                     # txnSortDate to keep them distinct; identical
#                     # (tenderId, txnSortDate) truly are duplicates.
#                     tender_id = payment.get("paymentTenderId") or ""
#                     txn_sort  = payment.get("txnSortDate") or ""
#                     payment_id = f"{tender_id}_{txn_sort}" if tender_id else f"{date_str}_{amount}_{txn_sort}"

#                     if payment_id not in processed_payment_ids[account_id]:
#                         if date_str:
#                             payment_dt = parse_datetime_flexible(date_str)
#                             month = payment_dt.strftime("%Y-%m")
#                             if month <= current_month_str:
#                                 payments_by_account[account_id][month] += amount
#                             processed_payment_ids[account_id].add(payment_id)
#                         else:
#                             logging.warning(
#                                 "[RUNNING_BALANCE][PAYMENT_SKIPPED] account=%s reason=missing_date raw=%s",
#                                 account_id, payment,
#                             )
#                 except Exception as e:
#                     logging.warning(
#                         "[RUNNING_BALANCE][PAYMENT_SKIPPED] account=%s reason=parse_error raw=%s err=%s",
#                         account_id, payment, e,
#                     )

#         # --- Adjustments ---
#         adjustments = summary.get("adjustments") or []
#         if isinstance(adjustments, list):
#             for adj in adjustments:
#                 if (adj.get("adjustmentType") or "").strip().upper() == "OAPY":
#                     continue
#                 try:
#                     date_str = adj.get("adjustmentTransactionDate")
#                     amount = float(adj.get("adjustmentAmt", 0.0))
#                     adj_id = adj.get("adjustmentId") or f"{date_str}_{amount}"

#                     if adj_id not in processed_adj_ids[account_id]:
#                         if date_str:
#                             adj_dt = parse_datetime_flexible(date_str)
#                             month = adj_dt.strftime("%Y-%m")
#                             if month <= current_month_str:
#                                 adjustments_by_account[account_id][month] += amount
#                             processed_adj_ids[account_id].add(adj_id)
#                         else:
#                             logging.warning(
#                                 "[RUNNING_BALANCE][ADJUSTMENT_SKIPPED] account=%s reason=missing_date raw=%s",
#                                 account_id, adj,
#                             )
#                 except Exception as e:
#                     logging.warning(
#                         "[RUNNING_BALANCE][ADJUSTMENT_SKIPPED] account=%s reason=parse_error raw=%s err=%s",
#                         account_id, adj, e,
#                     )

#     # ------------------------------------------------------------------
#     # 3. Build coverage premium by month (global)
#     # ------------------------------------------------------------------
#     premium_by_month = _build_coverage_premium_by_month(coverage_periods, current_month_cutoff)

#     # Build coverage details for output
#     sorted_periods = sorted(coverage_periods.items(), key=lambda x: x[1]["start_date"])
#     coverage_details = []
#     for (_s, _e), cov in sorted_periods:
#         detail = {
#             "period": f"{cov['start_date'].date()} to {cov['end_date'].date()}",
#             "net_premium": cov["net_premium"],
#         }
#         if "coverage_id" in cov:
#             detail["coverage_id"] = cov["coverage_id"]
#         coverage_details.append(detail)

#     # ------------------------------------------------------------------
#     # 4. Allocate premiums to accounts per month
#     #    For each month, split the premium evenly across active accounts.
#     #    If no account is active in that month, all accounts share equally
#     #    (fallback to prevent dropped premiums).
#     # ------------------------------------------------------------------
#     # {account_id: {month: allocated_premium}}
#     premiums_by_account: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
#     unallocated_premium_months: list[str] = []

#     all_account_ids = set(account_ids_ordered)

#     for month, total_premium in premium_by_month.items():
#         if month > current_month_str:
#             continue

#         # Find accounts active in this month
#         active_in_month = [
#             aid for aid in account_ids_ordered
#             if month in account_active_months.get(aid, set())
#         ]

#         if not active_in_month:
#             # No account has activity this month — share premium across ALL accounts
#             active_in_month = account_ids_ordered
#             if not active_in_month:
#                 unallocated_premium_months.append(month)
#                 logging.warning(
#                     "[RUNNING_BALANCE][PREMIUM_UNALLOCATED] month=%s premium=%.2f reason=no_accounts",
#                     month, total_premium,
#                 )
#                 continue

#         share = total_premium / len(active_in_month)
#         for aid in active_in_month:
#             premiums_by_account[aid][month] += share

#     if unallocated_premium_months:
#         logging.warning(
#             "[RUNNING_BALANCE] Unallocated premium months: %s", unallocated_premium_months
#         )

#     # ------------------------------------------------------------------
#     # 5. Calculate running balance PER ACCOUNT
#     # ------------------------------------------------------------------
#     per_account_results: dict[str, dict] = {}  # {account_id: {running_balance_result, final_balance}}

#     for account_id in account_ids_ordered:
#         acct_payments = dict(payments_by_account.get(account_id, {}))
#         acct_adjustments = dict(adjustments_by_account.get(account_id, {}))
#         acct_premiums = dict(premiums_by_account.get(account_id, {}))

#         rb_result, final_rb = calculate_running_balance(
#             monthly_payments=acct_payments,
#             monthly_adjustments=acct_adjustments,
#             monthly_premiums=acct_premiums,
#             initial_balance=0.0,
#         )
#         per_account_results[account_id] = {
#             "running_balance_result": rb_result,
#             "final_balance": final_rb,
#             "total_premiums": sum(acct_premiums.values()),
#             "total_payments": sum(acct_payments.values()),
#             "total_adjustments": sum(acct_adjustments.values()),
#         }
#         # logging.info(
#         #     "[RUNNING_BALANCE] account=%s final_balance=%.2f", account_id, final_rb
#         # )

#     # ------------------------------------------------------------------
#     # 6. Consolidated totals
#     # ------------------------------------------------------------------
#     final_total_balance = sum(r["final_balance"] for r in per_account_results.values())
#     total_premiums = sum(r["total_premiums"] for r in per_account_results.values())
#     total_payments = sum(r["total_payments"] for r in per_account_results.values())
#     total_adjustments = sum(r["total_adjustments"] for r in per_account_results.values())

#     # ------------------------------------------------------------------
#     # 7. System-reported balance
#     # ------------------------------------------------------------------
#     system_balance = 0.0
#     if system_reported_balances:
#         system_balance = sum(system_reported_balances.values())

#     difference = abs(final_total_balance - system_balance)
#     tolerance = 0.01

#     # ------------------------------------------------------------------
#     # 8. Format output — per-account tables then consolidated
#     # ------------------------------------------------------------------
#     def format_balance_table(balance_result: dict) -> str:
#         rows = []
#         rows.append("| Month | Premium | Payment | Adjustment | Running Balance |")
#         rows.append("|---|---:|---:|---:|---:|")
#         for month, data in sorted(balance_result.items()):
#             premium = f"${data.get('premium', 0.0):.2f}"
#             payment = f"${data.get('payment', 0.0):.2f}"
#             adjustment = f"${data.get('adjustment', 0.0):.2f}"
#             balance = f"${data.get('running_balance', 0.0):.2f}"
#             rows.append(f"| {month} | {premium} | {payment} | {adjustment} | {balance} |")
#         return "\n".join(rows)

#     results = []
#     results.append("## Running Balance Summary")
#     results.append("")

#     results.append("#### Coverage Periods")
#     # Coverage periods (render as standard markdown list)
#     for detail in coverage_details:
#         cov_id_label = f" (Coverage ID: {detail['coverage_id']})" if "coverage_id" in detail else ""
#         results.append(f"- {detail['period']} - Monthly Premium: ${detail['net_premium']:.2f}{cov_id_label}")
#     results.append("")

#     # Total summary
#     results.append("#### Summary")
#     results.append(f"- **Total Premiums Charged:** ${total_premiums:.2f}")
#     results.append(f"- **Total Payments Received:** ${total_payments:.2f}")
#     results.append(f"- **Total Adjustments:** ${total_adjustments:.2f}")
#     results.append(f"- **Billing Accounts:** {len(account_ids_ordered)}")
#     # results.append(
#     #     "- **Premium Allocation Note:** In these running balance calculations, the Premium column is not derived from invoice-issued premium amounts per account. "
#     #     "When multiple accounts are associated with the same coverage period/month, the running-balance premium amount is split evenly across those accounts. "
#     #     "When only one account is associated with the coverage period/month, no split is applied in the running balance calculation."
#     # )
#     results.append("")

#     # --- Per-account sections ---
#     for account_id in account_ids_ordered:
#         acct = per_account_results[account_id]

#         acct_rb = acct["running_balance_result"]
#         acct_final = acct["final_balance"]
#         acct_system = 0.0
#         if system_reported_balances:
#             acct_system = system_reported_balances.get(account_id, 0.0)

#         results.append(f"#### Billing Account {account_id}")
#         results.append(f"- **Active Months:** {len(account_active_months.get(account_id, set()))}")
#         results.append(f"- **Premiums Allocated:** ${acct['total_premiums']:.2f}")
#         results.append(f"- **Payments:** ${acct['total_payments']:.2f}")
#         results.append(f"- **Adjustments:** ${acct['total_adjustments']:.2f}")
#         results.append(
#             "- **Allocation Basis:** In this running balance table, the Premium amount shown for this account reflects an even split only when multiple accounts are associated with the same coverage period/month. "
#             "If only one account is associated with that coverage period/month, no split is applied in the running balance calculation. These are not invoice-issued per-account premium amounts."
#         )
#         results.append("")

#         if acct_rb:
#             results.append(format_balance_table(acct_rb))
#         else:
#             results.append("No transactions for this account.")
#         results.append("")

#     # --- Consolidated running balance table ---
#     # Build consolidated monthly data by summing across accounts
#     consolidated_monthly: dict[str, dict] = defaultdict(lambda: {
#         "premium": 0.0, "payment": 0.0, "adjustment": 0.0
#     })
#     for account_id in account_ids_ordered:
#         for month, data in per_account_results[account_id]["running_balance_result"].items():
#             consolidated_monthly[month]["premium"] += data.get("premium", 0.0)
#             consolidated_monthly[month]["payment"] += data.get("payment", 0.0)
#             consolidated_monthly[month]["adjustment"] += data.get("adjustment", 0.0)

#     # Recalculate consolidated running balance from summed monthly figures
#     consolidated_rb = {}
#     running = 0.0
#     for month in sorted(consolidated_monthly.keys()):
#         d = consolidated_monthly[month]
#         running += d["premium"] + d["payment"] + d["adjustment"]
#         consolidated_rb[month] = {
#             "premium": d["premium"],
#             "payment": d["payment"],
#             "adjustment": d["adjustment"],
#             "running_balance": round(running, 2),
#         }

#     if len(account_ids_ordered) > 1:
#         results.append("#### Consolidated Running Balance")
#         results.append("")
#         if consolidated_rb:
#             results.append(format_balance_table(consolidated_rb))
#         results.append("")

#     # ------------------------------------------------------------------
#     # 9. Critical fields for analyze_credit_balance_accuracy()
#     # ------------------------------------------------------------------
#     if final_total_balance < 0:
#         balance_type_str = "CREDIT (Member has overpaid)"
#     elif final_total_balance > 0:
#         balance_type_str = "OWED (Member owes)"
#     else:
#         balance_type_str = "ZERO (Balanced)"

#     is_accurate = abs(difference) <= tolerance
#     accuracy_status = "Accurate" if is_accurate else "Inaccurate"

#     results.append("#### Final Balance Check")
#     results.append(f"- **Final Calculated Running Balance:** ${final_total_balance:.2f}")
#     results.append(f"- **Final Calculated Running Balance Type:** {balance_type_str}")
#     results.append(f"- **System-Reported Balance:** ${system_balance:.2f}")
#     results.append(
#         f"- **System-Reported Balance Type:** "
#         f"{('CREDIT' if system_balance < 0 else 'OWED' if system_balance > 0 else 'ZERO')}"
#     )
#     results.append(f"- **Difference:** ${difference:.2f}")
#     results.append(f"- **Accuracy:** {accuracy_status}")

#     # Mismatch type
#     if not is_accurate:
#         if (final_total_balance < 0 and system_balance > 0) or (final_total_balance > 0 and system_balance < 0):
#             results.append(f"- **Mismatch Type:** Sign Mismatch")
#         elif (abs(final_total_balance) < 0.01 and abs(system_balance) >= 0.01) or (
#             abs(final_total_balance) >= 0.01 and abs(system_balance) < 0.01
#         ):
#             results.append(f"- **Mismatch Type:** Zero Mismatch")
#         else:
#             results.append(f"- **Mismatch Type:** Value Mismatch")

#     results.append("")

#     return "\n".join(results)
