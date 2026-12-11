import os
import json
import asyncio
from collections import defaultdict
from datetime import datetime
import sys
from pymongo import MongoClient

# Ensure project root is on sys.path when running as a subprocess
_base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _base_dir not in sys.path:
    sys.path.insert(0, _base_dir)

from app.case360_._llm import HumanMessage, AIMessage
from typing import List, Optional, TypedDict, Union

from app.case360_._mcp_tools import load_mcp_tools

class RunnableLambda:
    """Lightweight RunnableLambda replacement"""
    def __init__(self, func): self.func = func
    async def ainvoke(self, state):
        import asyncio
        if asyncio.iscoroutinefunction(self.func): return await self.func(state)
        return self.func(state)

class ToolException(Exception): pass

# Adjustment types to EXCLUDE from all billing output.
# Every other adjustment type is kept.
EXCLUDED_ADJUSTMENT_TYPES = {
    'CMZEROAD',  # Zero Adjustment
    '2NDADJ',    # Secondary Adjustment
    'ACCADJ',    # Accrual Adjustment
    'PAYINACC',  # PAY INST ACCRUAL
    'PREPAY',    # Adjustment from Prepayment
    'OAPY',      # OFFSET Duplicate Payment - added
}

from mcp import ClientSession, StdioServerParameters
from mcp.server.fastmcp import FastMCP
from mcp.client.stdio import stdio_client
from _blob_helpers import save_to_blob, load_from_blob
from _formathelpers import safe_float, create_date_cache, get_cached_date, safe_str, set_from_date, safe_list, format_table

import sys
sys.stdout.reconfigure(encoding='utf-8')
sys.stderr.reconfigure(encoding='utf-8')

import logging

# Configure file-based logging — _billing.py runs as an MCP subprocess so
# sys.stderr goes to the stdio pipe, not to any visible log file.
log_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "app", "log")
os.makedirs(log_dir, exist_ok=True)
log_file = os.path.join(log_dir, "mcp_billing_server.log")

formatter = logging.Formatter("%(asctime)s | %(levelname)s | %(message)s")
_root_logger = logging.getLogger()
_root_logger.setLevel(logging.INFO)


def _configure_billing_logger_once() -> None:
    """Avoid duplicate handlers when modules are imported multiple times."""
    file_handler_exists = any(
        isinstance(h, logging.FileHandler)
        and getattr(h, "baseFilename", None) == os.path.abspath(log_file)
        for h in _root_logger.handlers
    )
    if not file_handler_exists:
        _fh = logging.FileHandler(log_file, mode='a', encoding='utf-8')
        _fh.setLevel(logging.INFO)
        _fh.setFormatter(formatter)
        _root_logger.addHandler(_fh)

    stream_handler_exists = any(
        isinstance(h, logging.StreamHandler)
        and not isinstance(h, logging.FileHandler)
        and getattr(h, "stream", None) is sys.stderr
        for h in _root_logger.handlers
    )
    if not stream_handler_exists:
        _sh = logging.StreamHandler(sys.stderr)
        _sh.setLevel(logging.INFO)
        _sh.setFormatter(formatter)
        _root_logger.addHandler(_sh)


_configure_billing_logger_once()

mcp = FastMCP("billing")

from app.config import Config
global_config = Config()


# Update server parameters with environment variables
def create_server_params(script_path):
    # Set up environment for child processes
    env = os.environ.copy()
    # Add project root to PYTHONPATH to ensure imports work in subprocess
    env["PYTHONPATH"] = base_dir
    python_cmd = env.get("PYTHON_EXECUTABLE") or sys.executable or "python3"
    
    # Pass all environment variables to subprocess
    return StdioServerParameters(
        command=python_cmd,
        args=[script_path],
        env=env 
    )

# Verify script paths exist before creating server parameters
base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
server_path = os.path.join(base_dir,"app/case360_/workflow_server.py")
server_params = create_server_params(server_path)

class ComplexState(TypedDict, total=False):
    count: int
    billing_json: Optional[str]
    payment_json: Optional[str]
    member_found: Optional[bool]
    member_mrn: Optional[str]
    region_code: Optional[str]
    toDate: Optional[str]
    fromDate: Optional[str]
    messages: List[Union[HumanMessage, AIMessage]]  
    session_id: str


async def fetch_current_balances(acct_ids: list[str]) -> dict:
    """Fetch current balances by acct_id using CURRENT_BALANCE_QUERY."""
    if not acct_ids:
        return {}
    balances = {}

    try:
        async with stdio_client(server_params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = await load_mcp_tools(session)
                balance_tool = next((t for t in tools if t.name == "total_current_balance"), None)

                if not balance_tool:
                    logging.error("total_current_balance tool not found.")
                    return {}

                results = await asyncio.gather(
                    *[balance_tool.ainvoke({"acct_id": acct_id}) for acct_id in acct_ids],
                    return_exceptions=True
                )
    except Exception as e:
        logging.warning(f"[CURRENT_BALANCE] Failed to connect to balance service, skipping: {e}")
        return {}

    for acct_id, resp in zip(acct_ids, results):
        if isinstance(resp, Exception):
            logging.warning(f"[CURRENT_BALANCE] Query failed, defaulting to 0.0: {resp}")
            balances[acct_id] = 0.0
            continue

        data = resp
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except json.JSONDecodeError:
                balances[acct_id] = 0.0
                continue

        if isinstance(data, dict):
            data = [data]

        if isinstance(data, list) and data:
            row = data[0]
            val = row.get("CURRENT_BALANCE") or row.get("current_balance")
            balances[acct_id] = safe_float(val)
        else:
            balances[acct_id] = 0.0

    return balances


def filter_transactions_by_date_range(billing_data: list[dict], from_date_str: str, to_date_str: str, date_cache=None) -> list[dict]:
    """
    Filter billing data transactions by date range with optional caching.
    """
    if date_cache is None:
        date_cache = create_date_cache()
    
    if not from_date_str or not to_date_str:
        logging.warning("[DATE_FILTER] Missing date range, returning all data")
        return billing_data
    
    try:
        from_date = get_cached_date(from_date_str, date_cache)
        to_date = get_cached_date(to_date_str, date_cache)
        
        if not from_date or not to_date:
            logging.warning("[DATE_FILTER] Could not parse dates, returning all data")
            return billing_data
            
    except ValueError as e:
        logging.warning(f"[DATE_FILTER] Invalid date format: {e}, returning all data")
        return billing_data
    
    filtered_data = []

    excluded_adjustment_types = EXCLUDED_ADJUSTMENT_TYPES
    
    for billing_account in billing_data:
        if not isinstance(billing_account, dict):
            continue
        filtered_account = {
            "ormbAccountId": billing_account.get("ormbAccountId"),
            "accountNumber": billing_account.get("accountNumber"),
            "billingAccountName": billing_account.get("billingAccountName"),
            "membershipLineOfBusiness": billing_account.get("membershipLineOfBusiness"),
            "accountFTSummary": {}
        }
        
        account_ft_summary = billing_account.get("accountFTSummary", {})
        filtered_summary = {}
        
        # --- Filter Invoice Periods (with cache) ---
        invoices = account_ft_summary.get("invoicePeriods") or []
        filtered_invoices = []
        
        for invoice in invoices:
            if not isinstance(invoice, dict):
                continue

            invoice_date_str = invoice.get("invActivityEndDt") or invoice.get("invPayDueDt")
            if invoice_date_str:
                invoice_date = get_cached_date(invoice_date_str, date_cache)
                if invoice_date and from_date <= invoice_date <= to_date:
                    filtered_invoices.append(invoice)
        
        filtered_summary["invoicePeriods"] = filtered_invoices
        
        # --- Filter Payment Tenders (with cache) ---
        payments = account_ft_summary.get("paymentTenders") or []
        filtered_payments = []
        
        for payment in payments:
            if not isinstance(payment, dict):
                continue

            payment_date_str = payment.get("paymentTxnDate")
            if payment_date_str:
                payment_date = get_cached_date(payment_date_str, date_cache)
                if payment_date and from_date <= payment_date <= to_date:
                    filtered_payments.append(payment)
        
        filtered_summary["paymentTenders"] = filtered_payments
        
        # --- Include ALL Adjustments (NO date filtering) ---
        adjustments = account_ft_summary.get("adjustments") or []
        all_adjustments = []
        
        for adjustment in adjustments:
            if not isinstance(adjustment, dict):
                continue
            adj_type = safe_str(adjustment.get("adjustmentType", "")).upper()
            if adj_type not in excluded_adjustment_types:
                all_adjustments.append(adjustment)
        
        filtered_summary["adjustments"] = all_adjustments
        
        # --- Copy over other summary fields ---
        for key in account_ft_summary.keys():
            if key not in ["invoicePeriods", "paymentTenders", "adjustments"]:
                filtered_summary[key] = account_ft_summary[key]
        
        filtered_account["accountFTSummary"] = filtered_summary
        filtered_data.append(filtered_account)
    
    return filtered_data





async def get_billing_data_for_sql(user_id, smart_note_id, mrn, region_code, toDate, fromDate):

    logging.info(f"Calling billing_tool")
    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            tools = await load_mcp_tools(session)
            logging.info("Loaded MCP tools successfully.")
            billing_tool = next(t for t in tools if t.name == "billing_data")

            
            result = await billing_tool.ainvoke({
                "mrn": mrn,
                "region": region_code,
                "toDate": toDate,
                "fromDate": fromDate
            })

    if not result or (isinstance(result, str) and not result.strip()):
        logging.error("billing_tool returned empty or null result.")
        return {}

    billing_data = {}
    try:
        if isinstance(result, str):
            raw = result.strip()

            # Handle fenced payloads such as ```json ... ```
            if raw.startswith("```"):
                lines = raw.splitlines()
                if len(lines) >= 3 and lines[-1].strip().startswith("```"):
                    raw = "\n".join(lines[1:-1]).strip()

            try:
                billing_data = json.loads(raw)
            except json.JSONDecodeError:
                # Fallback for text-wrapped JSON payloads
                candidates = []

                obj_start, obj_end = raw.find("{"), raw.rfind("}")
                if obj_start != -1 and obj_end > obj_start:
                    candidates.append(raw[obj_start:obj_end + 1])

                arr_start, arr_end = raw.find("["), raw.rfind("]")
                if arr_start != -1 and arr_end > arr_start:
                    candidates.append(raw[arr_start:arr_end + 1])

                parsed = None
                for candidate in candidates:
                    try:
                        parsed = json.loads(candidate)
                        break
                    except json.JSONDecodeError:
                        continue

                if parsed is None:
                    preview = raw[:250].replace("\n", " ")
                    logging.error("JSON parsing error: response is non-JSON text. preview='%s'", preview)
                    return {}

                billing_data = parsed
        else:
            billing_data = result

        logging.info(f"Billing data retrieved successfully.")
    except Exception as e:
        logging.error(f"JSON parsing error: {e}")
        return {}
    return billing_data


def calculate_active_months(start_date_str, end_date_str, date_cache=None):
    """
    Calculate the number of active months between start and end date.
    
    Calculation Steps:
    1. Convert years to months (× 12)
    2. Convert weeks to days (× 7)
    3. Sum extra days
    4. Convert extra days to months (÷ 30.44 average days per month)
    5. Add everything together
    
    Args:
        start_date_str: Coverage start date
        end_date_str: Coverage end date
        date_cache: Optional date cache for performance
    
    Returns:
        float: Number of active months (e.g., 60.30)
    """
    if date_cache is None:
        date_cache = create_date_cache()
    
    start_date = get_cached_date(start_date_str, date_cache)
    end_date = get_cached_date(end_date_str, date_cache)
    
    if not start_date:
        return 0.0
    
    # Handle open-ended coverage (still active) or future dates
    if not end_date or end_date_str == _OPEN_ENDED_SENTINEL:
        end_date = datetime.utcnow().date()
    elif isinstance(end_date, datetime):
        end_date = end_date.date() if hasattr(end_date, 'date') else end_date
    
    if isinstance(start_date, datetime):
        start_date = start_date.date() if hasattr(start_date, 'date') else start_date
    
    # If end date is before start date, return 0
    if end_date < start_date:
        return 0.0
    
    # Calculate the difference in days
    delta = end_date - start_date
    total_days = delta.days
    
    # Convert to months using average days per month (30.44)
    months = total_days / 30.44
    
    return round(months, 2)


def extract_billing_account_summary(billing_account, date_cache=None, current_balance_override=None):
    """Extract billing account summary with optional date caching."""
    if date_cache is None:
        date_cache = {}
    
    account_ft_summary = billing_account.get("accountFTSummary") or {}
    if not isinstance(account_ft_summary, dict):
        account_ft_summary = {}
    account_status = account_ft_summary.get("accountStatus")

    # === 1. Get payment tenders safely ===
    payment_tenders = account_ft_summary.get("paymentTenders") or []
    if not isinstance(payment_tenders, list):
        payment_tenders = []

    # Filter PS tenders and exclude those with paymentTenderType == "OAPY"
    
    payment_exists = "No"
    latest_payment_received = 0.0
    last_payment_date = ""

    if payment_tenders:
        ps_tenders = [
            pt for pt in payment_tenders
            if pt.get("paymentTenderType") != "OAPY"
            and pt.get("paymentTypeFlag") == "PS"
            and not safe_str(pt.get("cancelReasonCode"))
            
        ]
        if ps_tenders:
            # Use max by parsed date for latest payment
            def parse_date(pt):
                d = pt.get("paymentTxnDate")
                return get_cached_date(d, date_cache) if d else None

            latest_tender = max(
                (pt for pt in ps_tenders if parse_date(pt)),
                key=parse_date,
                default=None
            )
            if latest_tender:
                payment_exists = "Yes"
                last_payment_date_str = latest_tender.get("paymentTxnDate")
                last_payment_date = last_payment_date_str

                contributing_tenders = [
                    pt for pt in ps_tenders
                    if pt.get("paymentTxnDate") == last_payment_date_str
                ]
                latest_payment_received = sum(
                    safe_float(pt.get("paymentAmount", 0))
                    for pt in contributing_tenders
                )

    
    # === Get Current Balance safely ===
    current_balance = current_balance_override
    if current_balance is None:
        current_balance = 0.0
    

    # === 2. Get coverage periods with active months calculation ===
    # NOTE: Coverage period data must be pre-merged into billing_account if needed
    # This is typically done by passing eligibility data separately and merging before extraction
    coverage_periods_with_months = []
    
    # Check if eligibility data was pre-merged into billing account
    eligibility_data = billing_account.get("eligibility") or []
    if isinstance(eligibility_data, list) and eligibility_data:
        # Calculate active months for each plan from eligibility
        for elig in eligibility_data:
            if not isinstance(elig, dict):
                continue
            
            # Extract dates from eligibility record
            start_date = elig.get("eligibilityStartDate") or elig.get("coverageStartDate") or elig.get("covgStartDate")
            end_date = elig.get("eligibilityEndDate") or elig.get("coverageEndDate") or elig.get("covgEndDate")
            active_months = calculate_active_months(start_date, end_date, date_cache)
            
            coverage_periods_with_months.append({
                "planCoverageId": elig.get("planCoverageId") or elig.get("planId"),
                "covgPeriod": elig.get("covgPeriod") or elig.get("eligibilityPeriod"),
                "covgStartDate": start_date,
                "covgEndDate": end_date,
                "activeMonths": active_months
            })

    # === 3. Adjustments and Charges ===
    total_current_adjustments = 0.0
    total_current_adjustments_dt = None
    adjustments = account_ft_summary.get("adjustments") or None
    
    if adjustments:
        # === FILTER EXCLUDED ADJUSTMENT TYPES ===
        excluded_adjustment_types = EXCLUDED_ADJUSTMENT_TYPES
        
        filtered_adjustments = [
            adj for adj in adjustments
            if safe_str(adj.get("adjustmentType", "")).upper() not in excluded_adjustment_types
        ]
        
        if not filtered_adjustments:
            total_current_adjustments = 0.0
            total_current_adjustments_dt = None
        else:
            # === FIND LATEST ADJUSTMENT DATE (skip None) ===
            dates = [
                get_cached_date(adj.get("adjustmentTransactionDate"), date_cache)
                for adj in filtered_adjustments
                if adj.get("adjustmentTransactionDate")
            ]
            dates = [d for d in dates if d]
            latest_date = max(dates) if dates else None

            # === CALCULATE TOTAL FOR LATEST DATE ===
            if latest_date:
                for adj in filtered_adjustments:
                    adj_date = get_cached_date(adj.get("adjustmentTransactionDate"), date_cache)
                    if adj_date and adj_date == latest_date:
                        total_current_adjustments += safe_float(adj.get("adjustmentAmt", 0))
                        total_current_adjustments_dt = adj_date
            else:
                total_current_adjustments = 0.0
                total_current_adjustments_dt = None
    else:
        logging.info(f"No adjustments found")

    # === Current Month Charge ===
    # Always show lastBilledAmount regardless of account status
    current_month_charge = safe_float(account_ft_summary.get("lastBilledAmount", 0))

    # === 4. Additional fields ===
    account_paid_thru_date = account_ft_summary.get("accountPaidThroughDt") or None

    ormb_id = billing_account.get('ormbAccountId')
    if ormb_id is not None and not isinstance(ormb_id, str):
        ormb_id = str(ormb_id)
    billing_dict = {
        "ormbAccountID": ormb_id,
        "accountNumber": billing_account.get('accountNumber', ""),
        "billingAccountName": billing_account.get('billingAccountName', ""),
        "payment_exists": payment_exists,
        "membershipLineofBusiness": billing_account.get('membershipLineOfBusiness', ""),
        "current_balance": f"${current_balance:.2f}",
        "latest_payment_received": f"${latest_payment_received:.2f}",
        "last_payment_date": last_payment_date,
        "total_current_adjustments": f"${total_current_adjustments:.2f}",
        "total_current_adjustments_dt": total_current_adjustments_dt,
        "current_month_charge": f"${current_month_charge:.2f}",
        "account_paid_thru_date": account_paid_thru_date,
        "coverage_periods": coverage_periods_with_months,
    }
    return billing_dict, current_balance

 
def extract_latest_invoice_data(billing_account) -> list[dict]:

    results = []

    summary = billing_account.get("accountFTSummary", {})
        
    ormb_account_id = billing_account.get("ormbAccountId")
    accountNumber = billing_account.get("accountNumber")
    invoice_id = summary.get("latestInvoiceId")
    billed_amount = safe_float(summary.get("lastBilledAmount"))
    latest_invoice_issue_date = summary.get("latestInvActivityEndDate")
    payment_due_date = summary.get("latestInvPaymentDueDate")
    latest_invoice_adjustments = safe_float(summary.get("latestInvAdj"))
    latest_invoice_payment_amount = safe_float(summary.get("latestInvPymt"))
    
    results.append({
        "Account ID": ormb_account_id,
        "Account Identifier": accountNumber,
        "Invoice ID": invoice_id,
        "Billed Amount": f"${safe_float(billed_amount):.2f}",
        "Invoice Issue Date": latest_invoice_issue_date,
        "Payment Due Date": payment_due_date,
        "Invoice Adjustments": f"${safe_float(latest_invoice_adjustments):.2f}",
        "Transaction Amount": f"${safe_float(latest_invoice_payment_amount):.2f}"
    })

    return results


def _format_account_heading(title: str, account_id, account_number) -> str:
    account_id_text = safe_str(account_id) or "Unknown Account"
    account_number_text = safe_str(account_number) or "Unknown"
    return f"**Billing Account ID:** {account_id_text}  \n**Account Identifier:** {account_number_text}"


def _format_empty_section_message(section_name: str, account_id, account_number) -> str:
    heading = _format_account_heading(section_name, account_id, account_number)
    return f"{heading}\n\n_No data available._"


def _join_section_blocks(blocks, empty_message: str = "_No data available._") -> str:
    non_empty_blocks = [block.strip() for block in blocks if isinstance(block, str) and block.strip()]
    return "\n\n---\n\n".join(non_empty_blocks) if non_empty_blocks else empty_message


def _join_compact_blocks(blocks, empty_message: str = "_No data available._") -> str:
    non_empty_blocks = [block.strip() for block in blocks if isinstance(block, str) and block.strip()]
    return "\n\n".join(non_empty_blocks) if non_empty_blocks else empty_message


def generate_billing_summary(summaries):
    """Formats the billing account summary section."""
    lines = []
    for s in summaries:
        account_id = s.get('ormbAccountID', 'None')
        account_number = s.get('accountNumber', 'None')
        lines.append(f"""**Billing Account ID:** {account_id}  
**Account Identifier:** {account_number}

- Payment Exists?: {s.get('payment_exists', 'None')}  
- Current Balance: {s.get('current_balance', 'None')}  
- Last Payment Received: {s.get('latest_payment_received', 'None')}  
- Last Payment Date: {s.get('last_payment_date', 'None')}  
- Last Adjustments: {s.get('total_current_adjustments', 'None')}  
- Last Adjustments Date: {s.get('total_current_adjustments_dt', 'None')}  
- Last Invoice Charge: {s.get('current_month_charge', 'None')}  
- Account Paid Thru Date: {s.get('account_paid_thru_date', 'None')}
""")
    return _join_compact_blocks(lines)


def get_invoice_status_display(status_code):
    """
    Maps invoice status codes to display-friendly values.
    
    Status codes:
    - "BX" → "Cancelled"
    - "BS" → ""
    """
    status_map = {
        "BX": "Cancelled",
        "BS": ""
    }
    
    if not status_code:
        return ""
    
    status_code = str(status_code).strip().upper()
    return status_map.get(status_code, status_code)

def generate_invoice_table(invoices, account_id, account_number):
    headers = [
        "Billing Account ID",
        "Bill ID",
        "Due Date",
        "Transaction Date",
        "Billed Month Charge",
        "Total Adjusted Month Charge",
        "Invoice Status"
    ]

    # Collect all rows first
    table_data = []
    invoices = [i for i in invoices if isinstance(i, dict)]


    # Sort invoices in reverse chronological order
    date_cache = create_date_cache()
    invoices.sort(
        key=lambda i: get_cached_date(i.get("invActivityEndDt"), date_cache)
                    or get_cached_date(i.get("invPayDueDt"), date_cache)
                    or datetime.min,
        reverse=True
    )

    for i in invoices:
        # Safely extract individual amount
        current_charge = safe_float(i.get("invoiceCurrDue"))
        total_charge = safe_float(i.get("invoiceCurrDue_total"))
        status_code = i.get("invoiceStatus", "")
        status_display = get_invoice_status_display(status_code)

        row = [
            account_id,
            i.get("cmInvoiceId", "Invalid"),
            i.get("invPayDueDt", "Invalid"),
            i.get("invActivityEndDt", "Invalid"),
            f"${current_charge:.2f}" if isinstance(current_charge, float) else current_charge,
            f"${total_charge:.2f}" if isinstance(total_charge, float) else total_charge,
            status_display
        ]
        table_data.append(row)

    # Determine which columns have at least one non-empty value
    keep_columns = [
        col_idx for col_idx in range(len(headers))
        if any(row[col_idx] not in (None, "", "Invalid") for row in table_data)
    ]

    # Filter headers and table data
    filtered_headers = [headers[i] for i in keep_columns]
    filtered_table_data = [[row[i] for i in keep_columns] for row in table_data]

    # Format markdown table
    heading = _format_account_heading("Invoice Details", account_id, account_number)
    return f"{heading}\n\n{format_table(filtered_table_data, filtered_headers)}"


def _normalize_grace_period_date(date_value, date_cache):
    if not date_value:
        return None

    if isinstance(date_value, str):
        date_text = date_value.strip()
        if not date_text:
            return None
        parsed_date = get_cached_date(date_text, date_cache)
        if parsed_date:
            return parsed_date.strftime("%Y-%m-%d")
        return date_text[:10] if len(date_text) >= 10 else date_text

    parsed_date = get_cached_date(date_value, date_cache)
    if parsed_date:
        return parsed_date.strftime("%Y-%m-%d")

    return str(date_value)


def collect_unique_grace_period_pairs(billing_data, date_cache=None):
    if date_cache is None:
        date_cache = create_date_cache()

    unique_pairs = []
    seen_pairs = set()

    for billing_account in billing_data or []:
        if not isinstance(billing_account, dict):
            continue
        account_ft_summary = billing_account.get("accountFTSummary") or {}
        if not isinstance(account_ft_summary, dict):
            account_ft_summary = {}
        invoice_periods = account_ft_summary.get("invoicePeriods") or []

        for invoice in invoice_periods:
            if not isinstance(invoice, dict):
                continue

            grace_start = _normalize_grace_period_date(invoice.get("gracePeriodStartDate"), date_cache)
            grace_end = _normalize_grace_period_date(invoice.get("gracePeriodEndDate"), date_cache)

            if not grace_start and not grace_end:
                continue

            pair = (grace_start or "", grace_end or "")
            if pair in seen_pairs:
                continue

            seen_pairs.add(pair)
            unique_pairs.append(pair)

    return unique_pairs


def generate_grace_period_table(grace_period_pairs):
    if not grace_period_pairs:
        return "_No grace period data available._"

    headers = ["Grace Period Start Date", "Grace Period End Date"]
    rows = [[start_date, end_date] for start_date, end_date in grace_period_pairs]
    return "### Grace Period Details\n\n" + format_table(rows, headers)

def generate_payment_table(payments, account_id, account_number):
    
    headers = ["Billing Account ID", "Transaction ID", "Payment Date", "Paid Amount", "Tender Type"]

    # === STEP 1: EXCLUDE OAPY PAYMENTS FIRST ===
    filtered_out_oapy = []
    non_oapy_payments = []
    
    payments = [p for p in payments if isinstance(p, dict)]

    # Sort payments in reverse chronological order
    date_cache = create_date_cache()
    payments.sort(
        key=lambda p: get_cached_date(p.get("paymentTxnDate"), date_cache) or datetime.min,
        reverse=True
    )

    for p in payments:
        tender_type = p.get("paymentTenderType")
        
        if tender_type == "OAPY":
            try:
                amount = safe_float(p.get("paymentAmount", 0))
            except (TypeError, ValueError):
                amount = 0.0
            
            filtered_out_oapy.append({
                "id": p.get("paymentTenderId"),
                "type": f"{tender_type}/{p.get('paymentTypeFlag')}",
                "amount": amount,
                "date": p.get("paymentTxnDate")
            })
        else:
            non_oapy_payments.append(p)
    
    
    if filtered_out_oapy:
        logging.info(f"[PAYMENT_TABLE] Filtered out {len(filtered_out_oapy)} OAPY payments:")

    # === STEP 1.5: EXCLUDE CANCELLED PAYMENTS ===
    filtered_out_cancelled = []
    non_cancelled_payments = []
    
    for p in non_oapy_payments:
        cancel_reason = safe_str(p.get("cancelReasonCode"))
        if cancel_reason:
            filtered_out_cancelled.append({
                "id": p.get("paymentTenderId"),
                "amount": safe_float(p.get("paymentAmount", 0)),
                "date": p.get("paymentTxnDate"),
                "cancel_reason": cancel_reason
            })
            continue
        
      
            
        non_cancelled_payments.append(p)
    
    if filtered_out_cancelled:
        logging.info(f"[PAYMENT_TABLE] Filtered out {len(filtered_out_cancelled)} cancelled payments with cancelReasonCode ")
        
    # === STEP 2: BUILD PS PAYMENT LIST ===
    ps_payments = [
        p for p in non_cancelled_payments
        if p.get("paymentTypeFlag") == "PS"
    ]
    
    def _payment_entry_signature(payment):
        """Create a row-level signature so duplicate tender IDs stay distinct."""
        return (
            safe_str(payment.get("paymentTenderId")),
            safe_str(payment.get("paymentTenderId_api_match")),
            round(abs(safe_float(payment.get("paymentAmount", 0))), 2),
            safe_str(payment.get("paymentTxnDate")),
            safe_str(payment.get("txnSortDate")),
            safe_str(payment.get("paymentTypeFlag")),
        )

    # === STEP 3: ONE-TO-ONE PX/PS MATCHING (reversed logic) ===
    matched_ps_entries = set()
    matched_px_entries = set()
    filtered_out_ps = []
    filtered_out_px = []
    
    # First pass: For each PX, find matching PS
    for px in non_cancelled_payments:
        if px.get("paymentTypeFlag") != "PX":
            continue
            
        px_id = px.get("paymentTenderId")
        px_signature = _payment_entry_signature(px)
        px_api_match_id = px.get("paymentTenderId_api_match")
        
        try:
            px_amount = safe_float(px.get("paymentAmount", 0))
            px_abs_amount = abs(px_amount)
        except (TypeError, ValueError):
            continue
        
        # Find first unmatched PS where paymentTenderId_api_match == PX paymentTenderId
        for ps in ps_payments:
            ps_id = ps.get("paymentTenderId")
            ps_api_match_id = ps.get("paymentTenderId_api_match")
            ps_signature = _payment_entry_signature(ps)
            
            # Skip if this PS is already matched
            if ps_signature in matched_ps_entries:
                continue
            
            try:
                ps_amount = safe_float(ps.get("paymentAmount"))
                ps_abs_amount = abs(ps_amount)
            except (TypeError, ValueError):
                continue
            
            # Check if PX and PS match by ID and absolute amount
            if (
                (px_id == ps_api_match_id or px_api_match_id == ps_id)
                and px_abs_amount == ps_abs_amount
            ):
                # Mark both as matched
                matched_ps_entries.add(ps_signature)
                matched_px_entries.add(px_signature)
                
                # Log the matched pair
                filtered_out_ps.append({
                    "id": ps_id,
                    "api_match_id": ps_api_match_id,
                    "amount": ps_amount,
                    "date": ps.get("paymentTxnDate")
                })
                
                filtered_out_px.append({
                    "id": px_id,
                    "amount": px_amount,
                    "date": px.get("paymentTxnDate")
                })
                
                break  # Stop searching for this PX - one-to-one match found

    # === STEP 4: BUILD FINAL FILTERED LIST ===
    filtered_payments = []
    for p in non_cancelled_payments:
        payment_type = p.get("paymentTypeFlag")
        payment_signature = _payment_entry_signature(p)
        
        # Exclude matched PS and PX payments
        if payment_type == "PS" and payment_signature in matched_ps_entries:
            continue
        if payment_type == "PX" and payment_signature in matched_px_entries:
            continue
        
        filtered_payments.append(p)
    
    if not filtered_payments:
        return f"{_format_account_heading('Payment Details', account_id, account_number)}\n\n_No data available._"

    table_data = [
        [
            account_id,
            p.get("paymentTenderId"),
            p.get("paymentTxnDate"),
            f"${safe_float(p.get('paymentAmount')):.2f}",
            p.get("paymentTenderType"),
        ]
        for p in filtered_payments
    ]

    keep_columns = [
        col_idx for col_idx in range(len(headers))
        if any(row[col_idx] not in (None, "", "Invalid") for row in table_data)
    ]

    filtered_headers = [headers[i] for i in keep_columns]
    filtered_table_data = [[row[i] if row[i] is not None else "" for i in keep_columns] for row in table_data]

    heading = _format_account_heading("Payment Details", account_id, account_number)
    return f"{heading}\n\n{format_table(filtered_table_data, filtered_headers)}"



def generate_adjustment_table(adjustments, account_id, date_cache=None, account_number=None):
    """Generate adjustment table with optional date cache."""
    if date_cache is None:
        date_cache = create_date_cache()
    
    headers = [
        "Billing Account ID",
        "Adjustment ID",
        "Adjustment Type",
        "Adjustment Date",
        "Adjustment Amount",
        "Adjustment Reason",
        "Cancel Reason",
    ]
    adjustments = [a for a in adjustments if isinstance(a, dict)]

    # Sort adjustments in reverse chronological order
    adjustments.sort(
        key=lambda a: get_cached_date(a.get("adjustmentTransactionDate"), date_cache) or datetime.min,
        reverse=True
    )
    
    table_data = [
        [
            account_id,
            a.get("adjustmentId"),
            a.get("adjustmentType"),
            a.get("adjustmentTransactionDate"),
            f"${safe_float(a.get('adjustmentAmt')):.2f}",
            a.get("adjReason"),
            a.get("cancelReasonDesc"),
        ]
        for a in adjustments
    ]

    keep_columns = [
        col_idx for col_idx in range(len(headers))
        if any(row[col_idx] not in (None, "", "Invalid") for row in table_data)
    ]

    filtered_headers = [headers[i] for i in keep_columns]
    filtered_table_data = [[row[i] if row[i] is not None else "" for i in keep_columns] for row in table_data]

    heading = _format_account_heading("Adjustment Details", account_id, account_number)
    return f"{heading}\n\n{format_table(filtered_table_data, filtered_headers)}"

def generate_coverage_period_table(coverage_periods, account_id, account_number):
    """
    Generate a table of coverage periods with active months for each plan coverage ID.
    Active Months is displayed as: 12.30 (2019-01-01, 2020-01-01)
    Calculated separately per billing account, plan coverage ID, and coverage period.
    """
    if not coverage_periods:
        return _format_empty_section_message("Coverage Period Details", account_id, account_number)
    
    headers = [
        "Billing Account ID",
        "Plan Coverage ID",
        "Coverage Period"
    ]
    
    table_data = []
    for cp in coverage_periods:
        if not isinstance(cp, dict):
            continue
        
        active_months = cp.get('activeMonths', 0.0)
        start_date = cp.get("covgStartDate") or ""
        end_date = cp.get("covgEndDate") or ""
        
        # Format: "12.30 (2019-01-01, 2020-01-01)"
        if start_date or end_date:
            active_months_display = f"{active_months:.2f} ({start_date}, {end_date})"
        else:
            active_months_display = f"{active_months:.2f}"
        
        row = [
            account_id,
            cp.get("planCoverageId", "Invalid"),
            cp.get("covgPeriod", "Invalid"),
            active_months_display
        ]
        table_data.append(row)
    
    if not table_data:
        return _format_empty_section_message("Coverage Period Details", account_id, account_number)
    
    # Determine which columns have at least one non-empty value
    keep_columns = [
        col_idx for col_idx in range(len(headers))
        if any(row[col_idx] not in (None, "", "Invalid") for row in table_data)
    ]
    
    filtered_headers = [headers[i] for i in keep_columns]
    filtered_table_data = [
        [row[i] if row[i] is not None else "" for i in keep_columns]
        for row in table_data
    ]
    
    heading = _format_account_heading("Coverage Period Details", account_id, account_number)
    return f"{heading}\n\n{format_table(filtered_table_data, filtered_headers)}"


def generatelobtable(lob, account_id, account_number):
    headers = ["Account Identifier", "Billing Account ID", "LOB"]
    table_data = [[account_number, account_id, lob]] 

    # Determine which columns have at least one non-empty value
    keep_columns = [
        col_idx for col_idx in range(len(headers))
        if any(row[col_idx] not in (None, "", "Invalid") for row in table_data)
    ]

    filtered_headers = [headers[i] for i in keep_columns]
    filtered_table_data = [
        [row[i] if row[i] is not None else "" for i in keep_columns]
        for row in table_data
    ]

    heading = _format_account_heading("Membership Line of Business", account_id, account_number)
    return f"{heading}\n\n{format_table(filtered_table_data, filtered_headers)}"




def extract_billing_data(from_date: str = "", to_date: str = "", user_id: str = "", smart_note_id: str = ""):
    async def fn(state):
        billing_data = state.get("billing_json", [])
        if not isinstance(billing_data, list):
            billing_data = []

        logging.info(f"Generating billing summary with date range: {from_date} to {to_date}")

        if not billing_data:
            state["messages"] = "No billing information found"
            return state
        
        # Create date cache for this entire extraction
        date_cache = create_date_cache()
        
        # Filter billing data by date range if dates are provided
        filtered_billing_data = billing_data
        if from_date and to_date and isinstance(from_date, str) and isinstance(to_date, str):
            filtered_billing_data = filter_transactions_by_date_range(billing_data, from_date, to_date, date_cache)

        # Fetch current balances once per account
        acct_ids = [
            ba.get("ormbAccountId")
            for ba in billing_data
            if ba.get("ormbAccountId")
        ]

        # current_balance_map = await fetch_current_balances(acct_ids)
        try:
            current_balance_map = await fetch_current_balances(acct_ids)
        except Exception as e:
            logging.warning(f"[CURRENT_BALANCE] Failed to fetch current balances, using 0.0 for all: {e}")
            current_balance_map = {}

        # --- Account summaries with shared date cache
        membershiplob_texts = []
        summaries = []
        current_balances = {}
        coverage_period_tables = []
        
        for billing_account in billing_data:
            if not isinstance(billing_account, dict):
                continue
            account_id = billing_account.get("ormbAccountId", "Unknown Account")
            account_number = billing_account.get("accountNumber", "Unknown")
            membershiplob_ = billing_account.get('membershipLineOfBusiness', "")
            if membershiplob_:
                if membershiplob_.strip() == "INDON":
                    membershiplob_ = "Individual On-Exchange"
                elif membershiplob_.strip() == "INDOFF":
                    membershiplob_ = "Individual Off-Exchange"
                else:
                    membershiplob_ = "Unknown"
            # Pass shared date cache to avoid re-parsing
            summary, current_balance = extract_billing_account_summary(billing_account, date_cache, current_balance_map.get(account_id))
            summaries.append(summary)
            current_balances[account_id] = current_balance
            lob_text = generatelobtable(membershiplob_, account_id, account_number)
            membershiplob_texts.append(lob_text)
            
            # Generate coverage period table for this account
            coverage_periods = summary.get("coverage_periods", [])
            if coverage_periods:
                coverage_table = generate_coverage_period_table(coverage_periods, account_id, account_number)
                coverage_period_tables.append(coverage_table)

        if current_balances:
            save_to_blob(
                user_id=user_id,
                smart_note_id=smart_note_id,
                memory_content=current_balances,
                blob_prefix="case360_smartnote_memory/current_balances_cache"
            )   

        billing_summary_text = generate_billing_summary(summaries)
        final_lob_section = _join_section_blocks(membershiplob_texts)


        # --- Generate per-account tables with shared date cache
        invoice_tables = []
        payment_tables = []
        adjustment_tables = []

        for billing_account in filtered_billing_data:
            if not isinstance(billing_account, dict):
                continue
            account_id = billing_account.get("ormbAccountId", "Unknown Account")
            account_number = billing_account.get("accountNumber", "Unknown")
            summary = billing_account.get("accountFTSummary", {})

            invoices = summary.get("invoicePeriods") or []
            payments = summary.get("paymentTenders") or []
            adjustments = summary.get("adjustments") or []
            
            if adjustments:
                adjustments = [
                    a for a in adjustments
                    if (a.get("adjustmentType", "").strip()) not in ('2NDADJ', 'CMZEROAD')
                ]

            if not invoices:
                invoice_tables.append(_format_empty_section_message("Invoice Details", account_id, account_number))
            if not payments:
                payment_tables.append(_format_empty_section_message("Payment Details", account_id, account_number))
            if not adjustments:
                adjustment_tables.append(_format_empty_section_message("Adjustment Details", account_id, account_number))
            if invoices:
                invoice_tables.append(generate_invoice_table(invoices, account_id, account_number))
            if payments:
                payment_tables.append(generate_payment_table(payments, account_id, account_number))
            if adjustments:
                adjustment_tables.append(generate_adjustment_table(adjustments, account_id, date_cache, account_number))
        final_invoice_section = _join_section_blocks(invoice_tables)
        final_payment_section = _join_section_blocks(payment_tables)
        final_adjustment_section = _join_section_blocks(adjustment_tables)
        final_coverage_period_section = _join_section_blocks(coverage_period_tables, "_No coverage period data available._")
        grace_period_pairs = collect_unique_grace_period_pairs(filtered_billing_data, date_cache)
        final_grace_period_section = generate_grace_period_table(grace_period_pairs)

        date_range_text = ""
        if from_date and to_date:
            date_range_text = f" ({from_date} to {to_date})"

        # Build detail sections conditionally based on data availability
        detail_sections = []
        section_num = 3
        
        # Coverage Period Details section removed per user request
        
        detail_sections.append(f"### {section_num}. Invoice Details\n\n" + final_invoice_section)
        section_num += 1
        detail_sections.append(f"### {section_num}. Payment Details\n\n" + final_payment_section)
        section_num += 1
        detail_sections.append(f"### {section_num}. Adjustment Details\n\n" + final_adjustment_section)
        section_num += 1
        
        if final_grace_period_section:
            detail_sections.append(f"### {section_num}. Grace Period Details\n\n" + final_grace_period_section.replace("### Grace Period Details\n\n", "", 1))
        
        detail_sections_text = "\n\n---\n\n".join(detail_sections)

        final_message = f"""
## Billing Summary{date_range_text}

### 1. Membership Line of Business
{final_lob_section}

---

### 2. Billing Account Summary
{billing_summary_text}

---

{detail_sections_text}
"""  

        state["messages"] = final_message.strip()
        return state

    return RunnableLambda(fn)



def safe_parse_json(data, field_name):
    """Safely parse JSON data with comprehensive error handling."""
    if data is None:
        return []
    
    # Handle empty strings
    if isinstance(data, str):
        if not data or not data.strip():
            return []
        
        data = data.strip()
        
        # Try to parse as JSON
        try:
            parsed = json.loads(data)
            
            # If it's a single dict, wrap in list
            if isinstance(parsed, dict):
                logging.info("Parsed single JSON object, wrapping in list")
                return [parsed]
            
            # If it's already a list, return it
            elif isinstance(parsed, list):
                logging.info(f"Parsed JSON list with {len(parsed)} items")
                return parsed
            
            else:
                logging.warning(f"Parsed JSON is neither list nor dict: {type(parsed)}")
                return []
        
        except json.JSONDecodeError as e:
            logging.error(f"[{field_name}] JSON decode error - {e}")
            return []
    
    # Handle list of strings (each string is JSON)
    if isinstance(data, list):
        result = []
        for idx, item in enumerate(data):
            if isinstance(item, str):
                try:
                    parsed_item = json.loads(item)
                    if isinstance(parsed_item, dict):
                        result.append(parsed_item)
                    elif isinstance(parsed_item, list):
                        result.extend(parsed_item)
                except json.JSONDecodeError as e:
                    logging.warning(f"Could not parse JSON string: {e}")
                    continue
            elif isinstance(item, dict):
                result.append(item)
        
        return result
    
    # Handle already-parsed dict
    if isinstance(data, dict):
        logging.info("Already a dict, wrapping in list")
        return [data]
    
    logging.warning(f"Unexpected data type {type(data)}")
    return []



def extract_group_subgroup_from_account_number(account_number):
    account_number = safe_str(account_number)
    parts = account_number.split('-') if account_number else []
    group_id = parts[1] if len(parts) > 1 else ""
    subgroup_id = parts[2] if len(parts) > 2 else ""
    return subgroup_id

def filter_cancelled_accounts(billing_accounts, cancelled_subgroup_ids):
    filtered_accounts = []
    cancelled_subgroup_ids = cancelled_subgroup_ids or []
    for acct in billing_accounts:
        account_number = acct.get("accountNumber", "")
        subgroup_id = extract_group_subgroup_from_account_number(account_number)
        # Remove if subgroup matches cancelled IDs
        if subgroup_id in cancelled_subgroup_ids:
            continue
        filtered_accounts.append(acct)

    logging.info(f"Filtered out {len(cancelled_subgroup_ids)} cancelled subgroup account(s).")
    return filtered_accounts


def dedupe_di_billing_accounts(billing_accounts):
    """
    Remove duplicate DI billing accounts when ormbAccountId and accountNumber
    are the same.

    Preserves the first occurrence and drops later duplicates.
    """
    if not billing_accounts:
        return billing_accounts

    deduped_accounts = []
    seen_keys = set()
    duplicate_count = 0

    for acct in billing_accounts:
        ormb_id = safe_str(acct.get("ormbAccountId"))
        account_number = safe_str(acct.get("accountNumber"))

        if ormb_id and account_number:
            acct_key = (ormb_id, account_number)
        else:
            # keep incomplete entries as-is
            acct_key = (
                safe_str(acct.get("ormbAccountId")),
                safe_str(acct.get("accountNumber")),
            )
        if acct_key in seen_keys:
            duplicate_count += 1
            logging.info("[ENRICHMENT] Removing duplicate DI billing account")
            continue

        seen_keys.add(acct_key)
        deduped_accounts.append(acct)

    if duplicate_count:
        logging.info(f"[ENRICHMENT] Removed {duplicate_count} duplicate DI billing account entries")
    else:
        logging.info("[ENRICHMENT] No duplicate DI billing account entries found")

    return deduped_accounts


def filter_di_adjustments_before_merge(di_billing_json, excluded_adjustment_types):
    logging.info("[ENRICHMENT] Filtering adjustments in DI JSON before merging with SQL data...")

    for billing_account in di_billing_json:
        if not isinstance(billing_account, dict):
            continue

        account_ft_summary = billing_account.get("accountFTSummary") or {}
        if not isinstance(account_ft_summary, dict):
            account_ft_summary = {}
            billing_account["accountFTSummary"] = account_ft_summary

        adjustments = account_ft_summary.get("adjustments", [])
        if adjustments:
            filtered_adjustments = [
                adj for adj in adjustments
                if isinstance(adj, dict) and safe_str(adj.get("adjustmentType", "")).upper() not in excluded_adjustment_types
            ]
            billing_account["accountFTSummary"]["adjustments"] = filtered_adjustments
        else:
            billing_account["accountFTSummary"]["adjustments"] = []
            logging.info("[ENRICHMENT] No adjustments found for account, skipping filtering")

    return di_billing_json


def build_statement_account_number_map(di_statements):
    statement_accounts = []
    if di_statements:
        for statement in di_statements:
            if not isinstance(statement, dict):
                continue
            stmt_billing_accounts = statement.get("statementBillingAccounts", [])
            if isinstance(stmt_billing_accounts, list):
                statement_accounts.extend(stmt_billing_accounts)

    ormb_to_account_numbers = defaultdict(list)
    for stmt_acct in statement_accounts:
        if not isinstance(stmt_acct, dict):
            continue
        ormb_id = stmt_acct.get("ormbAccountId")
        account_number = stmt_acct.get("accountNumber", "")

        if ormb_id:
            ormb_to_account_numbers[ormb_id].append(account_number)

    return ormb_to_account_numbers


_OPEN_ENDED_SENTINEL = "4000-12-31"  # Placeholder used for null/open-ended coverage end dates


def _is_active_coverage_end(cov_end_clean: str) -> bool:
    """Return True if the coverage end date represents an open / still-active period."""
    if not cov_end_clean:
        return False
    today = datetime.utcnow().date().isoformat()  # YYYY-MM-DD
    return cov_end_clean >= today or cov_end_clean == _OPEN_ENDED_SENTINEL


def _pick_account_number_by_latest_coverage(
    candidate_account_numbers: list,
    subgroup_coverage_map: dict,
) -> str:
    """
    Given a list of candidate accountNumbers for one ormbAccountId, pick the one
    whose subgroup has the best coverage using this priority:

      1. Single candidate → return it immediately (no lookup needed).
      2. Among candidates whose subgroup has ANY active period (end date >= today
         or == '4000-12-31'): pick the one with the most recent coverage start date.
      3. If no candidate has active coverage: pick the one whose subgroup has the
         latest termed coverage end date.
      4. If no subgroup_coverage_map data exists for any candidate: return first.

    accountNumber format: XX-GROUPID-SUBGROUPID-...
    subgroup_coverage_map: { subgroup_id: [(cov_start, cov_end), ...] }
    """
    if not candidate_account_numbers:
        return ""
    if len(candidate_account_numbers) == 1:
        return candidate_account_numbers[0]

    if not subgroup_coverage_map:
        return candidate_account_numbers[0]

    # ── Collect per-candidate metrics ──
    # Each entry: (account_number, is_active, latest_start, latest_end)
    scored = []

    for acct_num in candidate_account_numbers:
        subgroup_id = extract_group_subgroup_from_account_number(acct_num)
        if not subgroup_id:
            # No subgroup extractable — treat as lowest priority
            scored.append((acct_num, False, "", ""))
            continue

        periods = subgroup_coverage_map.get(subgroup_id, [])
        if not periods:
            scored.append((acct_num, False, "", ""))
            continue

        # Normalise dates and find the best period for this subgroup
        best_start = ""
        best_end = ""
        has_active = False

        for cov_start, cov_end in periods:
            start_clean = (cov_start.split("T")[0] if cov_end and "T" in str(cov_start) else str(cov_start or ""))
            end_clean   = (cov_end.split("T")[0]   if cov_end and "T" in str(cov_end)   else str(cov_end or ""))

            if not end_clean:
                end_clean = _OPEN_ENDED_SENTINEL  # treat null end as open-ended

            if _is_active_coverage_end(end_clean):
                has_active = True
                # Among active periods prefer latest start date
                if start_clean > best_start:
                    best_start = start_clean
                    best_end   = end_clean
            else:
                # Inactive: track latest end date (only if we haven't found active yet)
                if not has_active and end_clean > best_end:
                    best_end   = end_clean
                    best_start = start_clean

        scored.append((acct_num, has_active, best_start, best_end))

    # ── Priority 1: prefer candidates with active coverage ──
    active_candidates = [(acct, start, end) for acct, is_active, start, end in scored if is_active]

    if active_candidates:
        # Among active candidates pick the one with the most recent coverage start
        best = max(active_candidates, key=lambda x: x[1])  # x[1] = best_start
        chosen = best[0]
        return chosen

    # ── Priority 2: no active coverage — pick latest termed end date ──
    termed_candidates = [(acct, start, end) for acct, is_active, start, end in scored if end]

    if termed_candidates:
        best = max(termed_candidates, key=lambda x: x[2])  # x[2] = best_end
        chosen = best[0]
        return chosen

    # ── Priority 3: no coverage data found at all — return first candidate ──
    return candidate_account_numbers[0]


def merge_eligibility_into_billing_accounts(billing_accounts: list, eligibility_data: list) -> list:
    """
    Merge eligibility/coverage data into billing accounts for coverage period display.
    
    Matches eligibility records to billing accounts by account number (if available)
    or by ensuring all coverage belongs to the same member.
    
    Args:
        billing_accounts: List of billing account dictionaries
        eligibility_data: List of eligibility/coverage plan dictionaries
        
    Returns:
        billing_accounts with eligibility data merged in
    """
    if not billing_accounts or not eligibility_data:
        logging.info("[BILLING] No eligibility data to merge into billing accounts")
        return billing_accounts
    
    logging.info(f"[BILLING] Merging {len(eligibility_data)} eligibility records into {len(billing_accounts)} billing accounts")
    
    # Build eligibility index by account number and subgroup
    eligibility_by_account = defaultdict(list)
    eligibility_by_subgroup = defaultdict(list)
    all_eligibility = []  # Fallback: all eligibility records
    
    for elig in eligibility_data:
        if not isinstance(elig, dict):
            continue
        
        all_eligibility.append(elig)
        
        # Try to extract account number from eligibility
        # Common fields: ACCOUNT_NUMBER, accountNumber, BILLING_ACCOUNT_ID
        acct_num = (
            elig.get("ACCOUNT_NUMBER") or 
            elig.get("accountNumber") or 
            elig.get("accountIdentifier") or 
            ""
        ).strip()
        
        if acct_num:
            eligibility_by_account[acct_num].append(elig)
            
            # Also index by subgroup ID extracted from account number
            subgroup_id = extract_group_subgroup_from_account_number(acct_num)
            if subgroup_id:
                eligibility_by_subgroup[subgroup_id].append(elig)
    
    # Merge eligibility into each billing account
    for billing_account in billing_accounts:
        if not isinstance(billing_account, dict):
            continue
        
        account_number = safe_str(billing_account.get("accountNumber", ""))
        matched_eligibility = []
        
        # Strategy 1: Match by exact account number
        if account_number and account_number in eligibility_by_account:
            matched_eligibility = eligibility_by_account[account_number]
            logging.info(f"[BILLING] Matched {len(matched_eligibility)} eligibility records by account number: {account_number}")
        
        # Strategy 2: Match by subgroup ID
        elif account_number:
            subgroup_id = extract_group_subgroup_from_account_number(account_number)
            if subgroup_id and subgroup_id in eligibility_by_subgroup:
                matched_eligibility = eligibility_by_subgroup[subgroup_id]
                logging.info(f"[BILLING] Matched {len(matched_eligibility)} eligibility records by subgroup: {subgroup_id}")
        
        # Strategy 3: If single billing account, use all eligibility
        if not matched_eligibility and len(billing_accounts) == 1 and all_eligibility:
            matched_eligibility = all_eligibility
            logging.info(f"[BILLING] Single billing account - using all {len(matched_eligibility)} eligibility records")
        
        # Merge matched eligibility
        if matched_eligibility:
            billing_account["eligibility"] = matched_eligibility
            logging.info(f"[BILLING] Merged {len(matched_eligibility)} eligibility records into billing account {account_number}")
        else:
            billing_account["eligibility"] = []
            logging.info(f"[BILLING] No eligibility match for billing account {account_number}")
    
    return billing_accounts


def get_primary_billing_account(billing_accounts: list, subgroup_coverage_map: dict) -> dict:
    """
    After enrichment, identify the single 'primary' billing account whose
    account identifier is associated with the most recent subgroup coverage.

    Runs the same priority logic as _pick_account_number_by_latest_coverage
    but across ALL billing accounts (not just candidates for one ormbAccountId),
    so the reinstatement tool can reference exactly one concrete account.

    Returns:
        {
            "account_id":     ormbAccountId of the primary account,
            "account_identifier": accountIdentifier of the primary account,
            "subgroup_id":    subgroup extracted from the account identifier,
        }
        or {} if no usable account is found.
    """
    if not billing_accounts:
        return {}

    subgroup_coverage_map = subgroup_coverage_map or {}

    # Build flat list of (account_identifier, ormb_account_id) across all accounts
    all_candidates = []
    for acct in billing_accounts:
        if not isinstance(acct, dict):
            continue
        acct_num = safe_str(acct.get("accountNumber"))
        ormb_id  = safe_str(acct.get("ormbAccountId"))
        if acct_num and ormb_id:
            all_candidates.append((acct_num, ormb_id))

    if not all_candidates:
        return {}

    if not subgroup_coverage_map:
        # No coverage data — return first
        acct_num, ormb_id = all_candidates[0]
        return {
            "account_id":     ormb_id,
            "account_number": acct_num,
            "subgroup_id":    extract_group_subgroup_from_account_number(acct_num),
        }

    # Score each candidate exactly as _pick_account_number_by_latest_coverage does
    scored = []
    for acct_num, ormb_id in all_candidates:
        subgroup_id = extract_group_subgroup_from_account_number(acct_num)
        periods = subgroup_coverage_map.get(subgroup_id, []) if subgroup_id else []

        best_start = ""
        best_end   = ""
        has_active = False

        for cov_start, cov_end in periods:
            start_clean = (cov_start.split("T")[0] if cov_start and "T" in str(cov_start) else str(cov_start or ""))
            end_clean   = (cov_end.split("T")[0]   if cov_end   and "T" in str(cov_end)   else str(cov_end   or ""))
            if not end_clean:
                end_clean = _OPEN_ENDED_SENTINEL

            if _is_active_coverage_end(end_clean):
                has_active = True
                if start_clean > best_start:
                    best_start = start_clean
                    best_end   = end_clean
            else:
                if not has_active and end_clean > best_end:
                    best_end   = end_clean
                    best_start = start_clean

        scored.append((acct_num, ormb_id, has_active, best_start, best_end))

    # Priority 1: active coverage → latest start date
    active = [(a, o, s, e) for a, o, is_active, s, e in scored if is_active]
    if active:
        best = max(active, key=lambda x: x[2])  # x[2] = best_start
        acct_num, ormb_id = best[0], best[1]
    else:
        # Priority 2: latest termed end date
        termed = [(a, o, s, e) for a, o, is_active, s, e in scored if e]
        if termed:
            best = max(termed, key=lambda x: x[3])  # x[3] = best_end
            acct_num, ormb_id = best[0], best[1]
        else:
            acct_num, ormb_id = all_candidates[0]

    subgroup_id = extract_group_subgroup_from_account_number(acct_num)
    return {
        "account_id":     ormb_id,
        "account_number": acct_num,
        "subgroup_id":    subgroup_id,
    }


def map_account_numbers_from_statements(di_billing_json, di_statements, subgroup_coverage_map=None):
    logging.info("[ENRICHMENT] Mapping accountNumber from statements to billing accounts (coverage-aware)...")
    ormb_to_account_numbers = build_statement_account_number_map(di_statements)
    subgroup_coverage_map = subgroup_coverage_map or {}

    for billing_account in di_billing_json:
        if not isinstance(billing_account, dict):
            continue

        ormb_id = billing_account.get("ormbAccountId")

        if not ormb_id:
            billing_account["accountNumber"] = ""
            continue

        account_numbers = ormb_to_account_numbers.get(ormb_id, [])
        if not account_numbers:
            billing_account["accountNumber"] = ""
            continue

        chosen = _pick_account_number_by_latest_coverage(account_numbers, subgroup_coverage_map)
        billing_account["accountNumber"] = chosen
        logging.info(
            "[ENRICHMENT] ormbAccountId mapped → accountNumber assigned (from %d candidate(s))",
            len(account_numbers),
        )

    logging.info("[ENRICHMENT] accountNumber mapping complete")
    return di_billing_json


def filter_di_payment_cancellation_pairs(di_billing_json):
    logging.info("[ENRICHMENT] Filtering out PS/PX cancellation pairs from DI JSON...")

    total_excluded_ps_count = 0
    total_excluded_px_count = 0

    def _payment_entry_signature(payment):
        """Create a row-level signature so duplicate tender IDs stay distinct."""
        return (
            safe_str(payment.get("paymentTenderId")),
            safe_str(payment.get("paymentTenderId_api_match")),
            round(abs(safe_float(payment.get("paymentAmount", 0))), 2),
            safe_str(payment.get("paymentTxnDate")),
            safe_str(payment.get("txnSortDate")),
            safe_str(payment.get("paymentTypeFlag")),
        )

    for billing_account in di_billing_json:
        if not isinstance(billing_account, dict):
            continue

        account_ft_summary = billing_account.get("accountFTSummary") or {}
        if not isinstance(account_ft_summary, dict):
            account_ft_summary = {}
            billing_account["accountFTSummary"] = account_ft_summary

        di_payments = account_ft_summary.get("paymentTenders", [])
        if not isinstance(di_payments, list) or not di_payments:
            logging.info(f"[ENRICHMENT]: No payments found, skipping")
            continue

        logging.info(f"[ENRICHMENT]: Processing {len(di_payments)} total payments")

        ps_payments = [
            p for p in di_payments
            if isinstance(p, dict) and p.get("paymentTypeFlag") == "PS"
        ]

        matched_ps_entries = set()
        matched_px_entries = set()

        for px in di_payments:
            if not isinstance(px, dict) or px.get("paymentTypeFlag") != "PX":
                continue

            # Sri changes 1042 - start
            # Old code: skipped PX entries without cancelReasonCode, which left their
            # matching PS entries in the data and inflated "Last Payment Received".
            # cancel_reason = safe_str(px.get("cancelReasonCode"))
            # if not cancel_reason:
            #     continue
            # Sri changes 1042 - end

            px_id = px.get("paymentTenderId")
            px_api_match_id = px.get("paymentTenderId_api_match")
            px_signature = _payment_entry_signature(px)

            if px_signature in matched_px_entries:
                continue

            px_amount = safe_float(px.get("paymentAmount"))
            px_abs_amount = abs(px_amount)

            for ps in ps_payments:
                ps_id = ps.get("paymentTenderId")
                ps_api_match_id = ps.get("paymentTenderId_api_match")
                ps_signature = _payment_entry_signature(ps)

                ps_amount = safe_float(ps.get("paymentAmount", 0))
                ps_abs_amount = abs(ps_amount)
                if ps_signature in matched_ps_entries:
                    continue
                if (
                    (px_id == ps_id or px_id == ps_api_match_id or px_api_match_id == ps_id)
                    and px_abs_amount == ps_abs_amount
                ):
                    matched_ps_entries.add(ps_signature)
                    matched_px_entries.add(px_signature)
                    break

        filtered_di_payments = []
        excluded_ps_count = 0
        excluded_px_count = 0

        for payment in di_payments:
            if not isinstance(payment, dict):
                continue
            payment_type = payment.get("paymentTypeFlag")
            payment_signature = _payment_entry_signature(payment)

            if payment_type == "PS" and payment_signature in matched_ps_entries:
                excluded_ps_count += 1
                continue
            if payment_type == "PX" and payment_signature in matched_px_entries:
                excluded_px_count += 1
                continue
            if payment_type == "PX":
                excluded_px_count += 1
                continue

            filtered_di_payments.append(payment)

        original_count = len(di_payments)
        filtered_count = len(filtered_di_payments)
        billing_account["accountFTSummary"]["paymentTenders"] = filtered_di_payments

        if original_count != filtered_count:
            logging.info(f"[ENRICHMENT] ✓ Filtered {original_count - filtered_count} payments total, {filtered_count} remaining")
        else:
            logging.info(f"[ENRICHMENT]: No payments filtered (all {original_count} remain)")

        total_excluded_ps_count += excluded_ps_count
        total_excluded_px_count += excluded_px_count

    logging.info(f"[ENRICHMENT] Filtered out {total_excluded_ps_count} PS payments and {total_excluded_px_count} PX payments")
    logging.info("[ENRICHMENT] PS/PX filtering complete for all DI accounts")
    return di_billing_json


def filter_di_adjustment_cancellation_pairs(di_billing_json):
    logging.info("[ENRICHMENT] Filtering out AX/AD cancellation pairs from DI JSON...")

    total_excluded_ad_count = 0
    total_excluded_ax_count = 0

    for billing_account in di_billing_json:
        if not isinstance(billing_account, dict):
            continue

        account_ft_summary = billing_account.get("accountFTSummary") or {}
        if not isinstance(account_ft_summary, dict):
            account_ft_summary = {}
            billing_account["accountFTSummary"] = account_ft_summary

        di_adjustments = account_ft_summary.get("adjustments", [])
        if not isinstance(di_adjustments, list) or not di_adjustments:
            logging.info(f"[ENRICHMENT]: No adjustments found, skipping")
            continue

        logging.info(f"[ENRICHMENT]: Processing {len(di_adjustments)} total adjustments")

        ad_adjustments = [
            adj for adj in di_adjustments
            if isinstance(adj, dict) and adj.get("adjustmentTypeFlag") == "AD"
        ]

        matched_ad_ids = set()
        matched_ax_entries = set()

        for ax in di_adjustments:
            if not isinstance(ax, dict) or ax.get("adjustmentTypeFlag") != "AX":
                continue

            ax_id = ax.get("adjustmentId")
            ax_trans_date = ax.get("adjustmentTransactionDate")
            if (ax_id, ax_trans_date) in matched_ax_entries:
                continue

            ax_abs_amount = abs(safe_float(ax.get("adjustmentAmt")))

            for ad in ad_adjustments:
                ad_id = ad.get("adjustmentId")
                ad_trans_date = ad.get("adjustmentTransactionDate")
                if (ad_id, ad_trans_date) in matched_ad_ids:
                    continue

                ad_abs_amount = abs(safe_float(ad.get("adjustmentAmt", 0)))
                if ax_id == ad_id and ax_trans_date == ad_trans_date and ax_abs_amount == ad_abs_amount:
                    matched_ad_ids.add((ad_id, ad_trans_date))
                    matched_ax_entries.add((ax_id, ax_trans_date))
                    break

        filtered_di_adjustments = []
        excluded_ad_count = 0
        excluded_ax_count = 0

        for adj in di_adjustments:
            if not isinstance(adj, dict):
                continue
            adjustment_type = adj.get("adjustmentTypeFlag")
            adjustment_id = adj.get("adjustmentId")
            trans_date = adj.get("adjustmentTransactionDate")

            if adjustment_type == "AD" and (adjustment_id, trans_date) in matched_ad_ids:
                excluded_ad_count += 1
                continue
            if adjustment_type == "AX" and (adjustment_id, trans_date) in matched_ax_entries:
                excluded_ax_count += 1
                continue
            if adjustment_type == "AX":
                excluded_ax_count += 1
                continue

            filtered_di_adjustments.append(adj)

        original_count = len(di_adjustments)
        filtered_count = len(filtered_di_adjustments)
        billing_account["accountFTSummary"]["adjustments"] = filtered_di_adjustments

        if original_count != filtered_count:
            logging.info(f"[ENRICHMENT] ✓ Filtered {original_count - filtered_count} adjustments total, {filtered_count} remaining")
        else:
            logging.info(f"[ENRICHMENT]: No adjustments filtered (all {original_count} remain)")

        total_excluded_ad_count += excluded_ad_count
        total_excluded_ax_count += excluded_ax_count

    logging.info(f"[ENRICHMENT] Filtered out {total_excluded_ad_count} AD adjustments and {total_excluded_ax_count} AX adjustments")
    logging.info("[ENRICHMENT] AX/AD filtering complete for all DI accounts")
    return di_billing_json


def should_use_indoff_tools(di_billing_json, region_code):
    for billing_account in di_billing_json:
        if not isinstance(billing_account, dict):
            continue

        account_ft_summary = billing_account.get("accountFTSummary") or {}
        if not isinstance(account_ft_summary, dict):
            account_ft_summary = {}
        account_class = safe_str(account_ft_summary.get("customerClass", "")).upper()

        if account_class == "INDOFF" and region_code in ['SCR', 'NCR']:
            logging.info("[ENRICHMENT] Using INDOFF-specific tools")
            return True
    return False


def add_sql_only_accounts(di_billing_json, sql_account_map):
    logging.info("[ENRICHMENT] Adding SQL-only accounts to DI JSON...")

    di_billing_json = di_billing_json or []
    di_account_ids = {
        ba.get("ormbAccountId")
        for ba in di_billing_json
        if isinstance(ba, dict) and ba.get("ormbAccountId")
    }

    sql_only_accounts = set(sql_account_map.keys()) - di_account_ids

    for acct_id in sql_only_accounts:
        sql_entry = sql_account_map[acct_id]
        new_account = {
            "ormbAccountId": acct_id,
            "billingAccountName": "",
            "membershipLineOfBusiness": "",
            "accountFTSummary": {
                "invoicePeriods": sql_entry.get("invoicePeriods", []),
                "paymentTenders": sql_entry.get("paymentTenders", []),
                "adjustments": sql_entry.get("adjustments", [])
            }
        }
        di_billing_json.append(new_account)

    logging.info(f"[ENRICHMENT] DI JSON account count after adding stubs: {len(di_billing_json)}")
    return di_billing_json


def merge_sql_data_into_di_accounts(di_billing_json, sql_account_map, excluded_adjustment_types, date_cache, sql_cancelled_only_map=None):
    if sql_cancelled_only_map is None:
        sql_cancelled_only_map = defaultdict(set)

    for billing_account in di_billing_json:
        if not isinstance(billing_account, dict):
            continue

        account_ft_summary = billing_account.get("accountFTSummary") or {}
        if not isinstance(account_ft_summary, dict):
            account_ft_summary = {}
            billing_account["accountFTSummary"] = account_ft_summary

        adjustments = account_ft_summary.get("adjustments", [])
        filtered_adjustments = []
        if adjustments:
            filtered_adjustments = [
                adj for adj in adjustments
                if isinstance(adj, dict) and safe_str(adj.get("adjustmentType", "")).upper() not in excluded_adjustment_types
            ]
        billing_account["accountFTSummary"]["adjustments"] = filtered_adjustments

        acct_id = billing_account.get("ormbAccountId")
        if acct_id not in sql_account_map:
            continue

        sql_entry = sql_account_map[acct_id]
        account_ft_summary = billing_account.get("accountFTSummary") or {}
        if not isinstance(account_ft_summary, dict):
            account_ft_summary = {}
            billing_account["accountFTSummary"] = account_ft_summary

        if "accountNumber" not in billing_account:
            billing_account["accountNumber"] = sql_entry.get("accountNumber", "")

        original_invoices = account_ft_summary.get("invoicePeriods") or []
        sql_invoices = sql_entry.get("invoicePeriods") or []

        sql_invoice_amounts = {
            inv.get("cmInvoiceId"): inv.get("invoiceCurrDue")
            for inv in sql_invoices if isinstance(inv, dict) and inv.get("cmInvoiceId")
        }
        sql_invoice_totals = {
            inv.get("cmInvoiceId"): inv.get("invoiceCurrDue_total")
            for inv in sql_invoices if isinstance(inv, dict) and inv.get("cmInvoiceId")
        }
        sql_invoice_status = {
            inv.get("cmInvoiceId"): inv.get("invoiceStatus")
            for inv in sql_invoices if isinstance(inv, dict) and inv.get("cmInvoiceId")
        }

        existing_ids = {inv.get("cmInvoiceId") for inv in original_invoices if isinstance(inv, dict)}
        new_sql_invoices = [
            inv for inv in sql_invoices
            if isinstance(inv, dict) and inv.get("cmInvoiceId") not in existing_ids
        ]

        merged_invoices = original_invoices + new_sql_invoices
        for inv in merged_invoices:
            if not isinstance(inv, dict):
                continue
            inv_id = inv.get("cmInvoiceId")
            if "invoiceCurrDue_api" not in inv:
                inv["invoiceCurrDue_api"] = inv.get("invoiceCurrDue")
            sql_amount = sql_invoice_amounts.get(inv_id)
            if sql_amount is not None:
                inv["invoiceCurrDue"] = sql_amount
            sql_total = sql_invoice_totals.get(inv_id)
            if sql_total is not None:
                inv["invoiceCurrDue_total"] = sql_total
            sql_status = sql_invoice_status.get(inv_id)
            if sql_status is not None:
                inv["invoiceStatus"] = sql_status
            elif "invoiceStatus" not in inv:
                inv["invoiceStatus"] = ""

        # Sort invoices in reverse chronological order
        merged_invoices.sort(
            key=lambda inv: get_cached_date(inv.get("invActivityEndDt"), date_cache)
                         or get_cached_date(inv.get("invPayDueDt"), date_cache)
                         or datetime.min,
            reverse=True
        )
        account_ft_summary["invoicePeriods"] = merged_invoices

      
        
        original_payments = account_ft_summary.get("paymentTenders") or []
        sql_payments = sql_entry.get("paymentTenders") or []
        
        sql_lookup = defaultdict(lambda: defaultdict(list))
        for pay in sql_payments:
            if not isinstance(pay, dict):
                continue
            api_id = safe_str(pay.get("paymentTenderId_api_match"))
            amount = round(safe_float(pay.get("paymentAmount", 0)), 2)
            transaction_id = pay.get("paymentTenderId")
            sql_lookup[api_id][amount].append(transaction_id)

        sql_match_counts = defaultdict(lambda: defaultdict(int))
        for orig in original_payments:
            if not isinstance(orig, dict):
                continue
            orig_api_id = safe_str(orig.get("paymentTenderId_api_match") or orig.get("paymentTenderId"))
            orig_amount = round(safe_float(orig.get("paymentAmount", 0)), 2)
            if orig_api_id in sql_lookup and orig_amount in sql_lookup[orig_api_id]:
                transaction_ids = sql_lookup[orig_api_id][orig_amount]
                match_index = sql_match_counts[orig_api_id][orig_amount] % len(transaction_ids)
                sql_transaction_id = transaction_ids[match_index]
                sql_match_counts[orig_api_id][orig_amount] += 1
                orig["paymentTenderId_api_match"] = orig_api_id
                orig["paymentTenderId"] = sql_transaction_id

        original_dates = [
            get_cached_date(pay.get("paymentTxnDate"), date_cache)
            for pay in original_payments
            if isinstance(pay, dict) and pay.get("paymentTxnDate")
        ]
        earliest_date = min([d for d in original_dates if d], default=None)

        if earliest_date:
            filtered_sql_payments = [
                pay for pay in sql_payments
                if isinstance(pay, dict)
                and pay.get("paymentTxnDate")
                and get_cached_date(pay.get("paymentTxnDate"), date_cache)
                and get_cached_date(pay.get("paymentTxnDate"), date_cache) < earliest_date
            ]
        else:
            filtered_sql_payments = [pay for pay in sql_payments if isinstance(pay, dict)]

        existing_ids = {p.get("paymentTenderId") for p in original_payments if isinstance(p, dict) and p.get("paymentTenderId")}
        new_sql_payments = [
            sql_pay for sql_pay in filtered_sql_payments
            if sql_pay.get("paymentTenderId") not in existing_ids
        ]
        for sql_pay in new_sql_payments:
            logging.info(
                "[ENRICHMENT][MERGE_SQL_PAYMENT_ADD] account_id=%s paymentTenderId=%s paymentTenderId_api_match=%s amount=%s txn_date=%s cancel_reason=%s cancelled=%s",
                acct_id,
                sql_pay.get("paymentTenderId"),
                sql_pay.get("paymentTenderId_api_match"),
                sql_pay.get("paymentAmount"),
                sql_pay.get("paymentTxnDate"),
                sql_pay.get("cancelReasonCode"),
                bool(safe_str(sql_pay.get("cancelReasonCode"))),
            )
        merged_payments = new_sql_payments + original_payments

        # === MARK DI PAYMENTS THAT MATCH CANCELLED-ONLY SQL PAYMENTS ===
        cancelled_only_set = sql_cancelled_only_map.get(acct_id, set())
        if cancelled_only_set:
            for di_payment in merged_payments:
                if not isinstance(di_payment, dict):
                    continue
                di_api_id = safe_str(di_payment.get("paymentTenderId_api_match") or di_payment.get("paymentTenderId"))
                di_amount_str = str(di_payment.get("paymentAmount") or "0.0")

                if (di_api_id, di_amount_str) in cancelled_only_set:
                    if not di_payment.get("cancelReasonCode"):
                        di_payment["cancelReasonCode"] = "BSC_SQL_CANCELLED_ONLY"
                        di_payment["cancelReasonDesc"] = "Marked cancelled from SQL data (no non-cancelled counterpart)"
                        logging.info(
                            "[ENRICHMENT][MARK_DI_CANCELLED] account_id=%s paymentTenderId=%s paymentTenderId_api_match=%s amount=%s (matched cancelled-only SQL)",
                            acct_id,
                            di_payment.get("paymentTenderId"),
                            di_api_id,
                            di_amount_str,
                        )

        # Sort payments in reverse chronological order
        merged_payments.sort(
            key=lambda p: get_cached_date(p.get("paymentTxnDate"), date_cache) or datetime.min,
            reverse=True
        )
        account_ft_summary["paymentTenders"] = merged_payments

        original_adjustments = account_ft_summary.get("adjustments") or []
        sql_adjustments = sql_entry.get("adjustments") or []
        original_dates = [
            get_cached_date(adj.get("adjustmentTransactionDate"), date_cache)
            for adj in original_adjustments
            if isinstance(adj, dict) and adj.get("adjustmentTransactionDate")
        ]
        earliest_date = min([d for d in original_dates if d], default=None)
        existing_adj_ids = {
            adj.get("adjustmentId")
            for adj in original_adjustments
            if isinstance(adj, dict) and adj.get("adjustmentId")
        }

        filtered_sql_adjustments = []
        for adj in sql_adjustments:
            if not isinstance(adj, dict):
                continue
            adj_id = adj.get("adjustmentId")
            adj_date = get_cached_date(adj.get("adjustmentTransactionDate"), date_cache)
            if adj_id not in existing_adj_ids:
                if not earliest_date or not adj_date or adj_date < earliest_date:
                    filtered_sql_adjustments.append(adj)
                else:
                    filtered_sql_adjustments.append(adj)

        merged_adjustments = filtered_sql_adjustments + original_adjustments

        # Sort adjustments in reverse chronological order
        merged_adjustments.sort(
            key=lambda a: get_cached_date(a.get("adjustmentTransactionDate"), date_cache) or datetime.min,
            reverse=True
        )
        account_ft_summary["adjustments"] = merged_adjustments
        billing_account["accountFTSummary"] = account_ft_summary

    return di_billing_json


async def enrich_di_billing_data_with_sql(
    user_id: str,
    di_billing_json: list[dict],
    di_statements: list[dict],
    mrn: str,
    region_code: str,
    fromDate: str,
    toDate: str,
    cancelled_subgroup_ids: list[str],
    subgroup_coverage_map: dict = None,
):
    """
    Append invoicePeriods, paymentTenders, adjustments in DI billing data with SQL results.
    Also includes SQL-only accounts that don't exist in DI JSON.
    """

    di_billing_json = di_billing_json or []
    di_statements = di_statements or []
    subgroup_coverage_map = subgroup_coverage_map or {}

    excluded_adjustment_types = EXCLUDED_ADJUSTMENT_TYPES
    di_billing_json = filter_di_adjustments_before_merge(di_billing_json, excluded_adjustment_types)
    di_billing_json = map_account_numbers_from_statements(di_billing_json, di_statements, subgroup_coverage_map)

    # === STEP 0b.1: REMOVE DUPLICATE DI BILLING ACCOUNTS ===
    logging.info("[ENRICHMENT] Deduplicating DI billing accounts by ormbAccountId and accountNumber...")
    di_billing_json = dedupe_di_billing_accounts(di_billing_json)
    di_billing_json = filter_di_payment_cancellation_pairs(di_billing_json)
    di_billing_json = filter_di_adjustment_cancellation_pairs(di_billing_json)
    
    
    # Create shared date cache for entire enrichment operation
    date_cache = create_date_cache()

    # Determine which tools to use based on customerClass and region ===
    use_indoff_tools = should_use_indoff_tools(di_billing_json, region_code)
    
    # STEP 1: Get SQL billing data in DI format
    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            tools = await load_mcp_tools(session)

            invoice_data = []
            payments_data = []
            adjustment_data = []
            tools_used = "STANDARD"  # Track which tools were actually used
            attempt_count = 0
            max_attempts = 2  # Try at most 2 tool sets

            # === PRIMARY ATTEMPT: Try initial tool set ===
            while attempt_count < max_attempts:
                attempt_count += 1
                
                if attempt_count == 1:
                    # FIRST ATTEMPT: Try INDOFF tools if detected, otherwise standard
                    if use_indoff_tools:
                        logging.info("[ENRICHMENT] ATTEMPT 1: Trying INDOFF-specific tools...")
                        current_tool_set = "INDOFF"
                        
                        inv_tool = next((t for t in tools if t.name == "invoice_data_indoff"), None)
                        pymnt_adj_tool = next((t for t in tools if t.name == "pymnt_adj_data_indoff"), None)
                        adj_tool = next((t for t in tools if t.name == "adj_data_indoff"), None)
                        
                        # Check if INDOFF tools exist
                        if not inv_tool or not pymnt_adj_tool:
                            logging.warning("[ENRICHMENT] INDOFF-specific tools not found, skipping to standard tools")
                            attempt_count = 1  # Reset to force standard tools on next iteration
                            use_indoff_tools = False
                            continue
                    else:
                        logging.info("[ENRICHMENT] ATTEMPT 1: Trying standard tools...")
                        current_tool_set = "STANDARD"
                        
                        inv_tool = next((t for t in tools if t.name == "invoice_data"), None)
                        pymnt_adj_tool = next((t for t in tools if t.name == "pymnt_adj_data"), None)
                        adj_tool = next((t for t in tools if t.name == "adj_data"), None)
                        
                        if not inv_tool or not pymnt_adj_tool:
                            logging.error("[ENRICHMENT] Standard tools not found")
                            return di_billing_json, False
                        
                elif attempt_count == 2:
                    # SECOND ATTEMPT: Try the OTHER tool set
                    if current_tool_set == "INDOFF":
                        logging.warning("[ENRICHMENT] INDOFF tools returned no data, ATTEMPT 2: Trying standard tools...")
                        current_tool_set = "STANDARD"
                        
                        inv_tool = next((t for t in tools if t.name == "invoice_data"), None)
                        pymnt_adj_tool = next((t for t in tools if t.name == "pymnt_adj_data"), None)
                        adj_tool = next((t for t in tools if t.name == "adj_data"), None)
                        
                        if not inv_tool or not pymnt_adj_tool:
                            logging.error("[ENRICHMENT] Standard tools not found")
                            break
                    else:
                        logging.warning("[ENRICHMENT] Standard tools returned no data, ATTEMPT 2: Trying INDOFF-specific tools...")
                        current_tool_set = "INDOFF"
                        
                        inv_tool = next((t for t in tools if t.name == "invoice_data_indoff"), None)
                        pymnt_adj_tool = next((t for t in tools if t.name == "pymnt_adj_data_indoff"), None)
                        adj_tool = next((t for t in tools if t.name == "adj_data_indoff"), None)
                        
                        if not inv_tool or not pymnt_adj_tool:
                            logging.warning("[ENRICHMENT] INDOFF-specific tools not found")
                            break
                # === RUN QUERIES CONCURRENTLY ===
                try:
                    invoice_data, payments_data, adjustment_data = await asyncio.gather(
                        asyncio.wait_for(inv_tool.ainvoke({"rmrn": mrn}), timeout=15.0),
                        asyncio.wait_for(pymnt_adj_tool.ainvoke({"rmrn": mrn}), timeout=15.0),
                        asyncio.wait_for(adj_tool.ainvoke({"rmrn": mrn}), timeout=15.0) if adj_tool else asyncio.sleep(0, result=[]),
                        return_exceptions=True
                    )
                    
                    # Handle exceptions
                    if isinstance(invoice_data, Exception):
                        logging.error(f"[ENRICHMENT] {current_tool_set} Invoice query failed: {invoice_data}")
                        invoice_data = []
                    if isinstance(payments_data, Exception):
                        logging.error(f"[ENRICHMENT] {current_tool_set} Payments query failed: {payments_data}")
                        payments_data = []
                    if isinstance(adjustment_data, Exception):
                        logging.error(f"[ENRICHMENT] {current_tool_set} Adjustment query failed: {adjustment_data}")
                        adjustment_data = []
                
                except asyncio.TimeoutError as e:
                    logging.error(f"[ENRICHMENT] {current_tool_set} query timeout: {e}")
                    invoice_data, payments_data, adjustment_data = [], [], []

                # === PARSE DATA ===
                invoice_data = safe_parse_json(invoice_data, f"invoice_data_{current_tool_set.lower()}")
                payments_data = safe_parse_json(payments_data, f"payments_data_{current_tool_set.lower()}")
                adjustment_data = safe_parse_json(adjustment_data, f"adjustment_data_{current_tool_set.lower()}")
                
                logging.info(f"[ENRICHMENT] {current_tool_set} ATTEMPT {attempt_count} results: {len(invoice_data)} invoices, {len(payments_data)} payments, {len(adjustment_data)} adjustments")
                
                # === CHECK IF WE HAVE DATA ===
                if invoice_data or payments_data or adjustment_data:
                    logging.info(f"[ENRICHMENT] SUCCESS using {current_tool_set} tools")
                    tools_used = current_tool_set
                    break  # Exit loop - we have data!
                else:
                    logging.warning(f"[ENRICHMENT] {current_tool_set} tools returned no data, will try fallback...")
                    if attempt_count < max_attempts:
                        # Reset data for next attempt
                        invoice_data = []
                        payments_data = []
                        adjustment_data = []
            
            # === FINAL CHECK: No data from either tool set ===
            if not invoice_data and not payments_data and not adjustment_data:
                logging.warning("[ENRICHMENT] No data returned from any tools (INDOFF or Standard)")
                isCancelled = False
                return di_billing_json, isCancelled
            
            logging.info(f"[ENRICHMENT] Using {tools_used} tools - Retrieved {len(invoice_data)} invoices, {len(payments_data)} payments, {len(adjustment_data)} adjustments")

            
            # STEP 2a: Build SQL billing map by account
            sql_account_map = defaultdict(lambda: {
                "invoicePeriods": [],
                "paymentTenders": [],
                "adjustments": []
            })

            # Track cancelled-only SQL payments: (pay_tender_id, amount) combos that are cancelled in SQL
            # but have no non-cancelled counterpart
            sql_cancelled_only_map = defaultdict(set)  # acct_id -> set of (api_match_id, amount_str)

            # First pass: collect all non-cancelled and cancelled SQL payment signatures
            sql_noncancelled_payments = defaultdict(set)  # acct_id -> set of (api_id, amount_str)
            sql_all_cancelled_payments = defaultdict(set)  # acct_id -> set of (api_id, amount_str)

            for row in payments_data:
                if not isinstance(row, dict):
                    continue
                acct_id = row.get('BILLING_ACCT_ID')
                trans_type = safe_str(row.get("TRANS_TYPE"))
                cancelReasonCode_ = safe_str(row.get("CANCEL_REASON"))

                if trans_type != 'PAYMENT':
                    continue

                pay_api_id = str(row.get("PAY_TENDER_ID") or "")
                amount_str = str(row.get("AMOUNT") or "0.0")

                if cancelReasonCode_ == "":
                    sql_noncancelled_payments[acct_id].add((pay_api_id, amount_str))
                # Sri changes 1042 - start
                # Old code: only tracked BSC, missing PTR.
                # elif cancelReasonCode_ == "BSC":
                #     sql_all_cancelled_payments[acct_id].add((pay_api_id, amount_str))
                elif cancelReasonCode_ in ("BSC", "PTR"):
                    # Track BSC (Bill Segment Cancellation) and PTR (Payment Transfer) cancel reasons.
                    # Other cancel reasons are not yet confirmed - add here if needed in future.
                    sql_all_cancelled_payments[acct_id].add((pay_api_id, amount_str))
                # Sri changes 1042 - end

            # Now determine cancelled-only: cancelled but NO non-cancelled match
            for acct_id in sql_all_cancelled_payments:
                for (api_id, amount_str) in sql_all_cancelled_payments[acct_id]:
                    if (api_id, amount_str) not in sql_noncancelled_payments[acct_id]:
                        sql_cancelled_only_map[acct_id].add((api_id, amount_str))
                        logging.info(
                            "[ENRICHMENT][SQL_CANCELLED_ONLY] account_id=%s pay_api_id=%s amount=%s (will be marked in DI)",
                            acct_id,
                            api_id,
                            amount_str,
                        )

            # Fill invoicePeriods
            for row in invoice_data:
                if not isinstance(row, dict):
                    continue
                acct_id = row.get("BILLING_ACCT_ID")
                if not acct_id:
                    continue

                # Use cached date parsing
                trans_date = get_cached_date(row.get("TRANSACTION_DT"), date_cache)
                due_date = get_cached_date(row.get("DUE_DT"), date_cache)
                
                sql_account_map[acct_id]["invoicePeriods"].append({
                    "cmInvoiceId": row.get("BILL_ID"),
                    "invPayDueDt": due_date.strftime("%Y-%m-%d") if due_date else None,
                    "invActivityEndDt": trans_date.strftime("%Y-%m-%d") if trans_date else None,
                    "invoiceCurrDue": safe_float(row.get("TRANSACTION_AMOUNT", 0)),
                    "invoiceCurrDue_total": safe_float(row.get("TRANSACTION_AMOUNT_TOT", 0)),
                    "invoiceBalAfterCurrDue": 0.0,
                    "invoiceStatus": row.get("INVOICE_STATUS")
                })

            # Fill paymentTenders
            for row in payments_data:
                if not isinstance(row, dict):
                    continue
                acct_id = row.get('BILLING_ACCT_ID')
                if not acct_id:
                    continue

                cancelReasonCode_ = safe_str(row.get("CANCEL_REASON"))
                tender_type = safe_str(row.get("TENDER_TYPE_CD"))
                trans_type = safe_str(row.get("TRANS_TYPE"))
                logging.info(
                    "[ENRICHMENT][SQL_PAYMENT_ROW] account_id=%s transaction_id=%s pay_tender_id=%s trans_type=%s tender_type=%s amount=%s cancel_reason=%s cancelled=%s",
                    acct_id,
                    row.get("TRANSACTION_ID"),
                    row.get("PAY_TENDER_ID"),
                    trans_type,
                    tender_type,
                    row.get("AMOUNT"),
                    cancelReasonCode_,
                    bool(cancelReasonCode_),
                )
                
                
                if trans_type == 'PAYMENT' and cancelReasonCode_ == "":
                    pymntTypeFlg_ = 'PS'
                    trans_date = get_cached_date(row.get("TRANSACTION_DATE"), date_cache)
                    payment_entry = {
                        "paymentTenderId": row.get("TRANSACTION_ID") if row.get("TRANSACTION_ID") else None,
                        "paymentTenderId_api_match": row.get("PAY_TENDER_ID") if row.get("PAY_TENDER_ID") else None,
                        "paymentTxnDate": trans_date.strftime("%Y-%m-%d") if trans_date else None,
                        "paymentPostDate": trans_date.strftime("%Y-%m-%d") if trans_date else None,
                        "paymentAmount": row.get("AMOUNT") if row.get("AMOUNT") else "0.0",
                        "paymentTenderType": tender_type,
                        "paymentTypeFlag": pymntTypeFlg_,
                        "cancelReasonCode": '',
                        "cancelReasonDesc": '',
                        "txnSortDate": row.get('TRANSACTION_DATE_TIME', ''),
                        "ftFreezeDateTime": "",
                        "sourceSystem": "SQL_PAYMENTS_QUERY",
                    }
                    sql_account_map[acct_id]["paymentTenders"].append(payment_entry)
                    logging.info(
                        "[ENRICHMENT][SQL_PAYMENT_ADD] account_id=%s paymentTenderId=%s paymentTenderId_api_match=%s amount=%s txn_date=%s cancel_reason=%s cancelled=%s",
                        acct_id,
                        payment_entry.get("paymentTenderId"),
                        payment_entry.get("paymentTenderId_api_match"),
                        payment_entry.get("paymentAmount"),
                        payment_entry.get("paymentTxnDate"),
                        payment_entry.get("cancelReasonCode"),
                        False,
                    )

                elif trans_type == 'PAYMENT' and cancelReasonCode_ != "":
                    logging.info(
                        "[ENRICHMENT][SQL_PAYMENT_SKIP_CANCELLED] account_id=%s transaction_id=%s pay_tender_id=%s amount=%s cancel_reason=%s",
                        acct_id,
                        row.get("TRANSACTION_ID"),
                        row.get("PAY_TENDER_ID"),
                        row.get("AMOUNT"),
                        cancelReasonCode_,
                    )
            
                # === CAPTURE OAPY WITH BSC CANCEL REASON - ADD AS PS + PX PAIR ===
                if tender_type == 'OAPY' and cancelReasonCode_ == 'BSC':
                    trans_date = get_cached_date(row.get("TRANSACTION_DATE"), date_cache)
                    original_amount = row.get("AMOUNT")
                    
                    try:
                        amount_float = safe_float(original_amount or 0.0)
                        reversed_amount = -amount_float  # Negate for reversal
                    except ValueError:
                        reversed_amount = 0.0
                    
                    # === Create PS entry (original amount, negative) ===
                    ps_entry = {
                        "paymentTenderId": row.get('TRANSACTION_ID') if row.get('TRANSACTION_ID') else None,
                        "paymentTenderType": "OAPY",
                        "paymentTxnDate": trans_date.strftime("%Y-%m-%d") if trans_date else None,
                        "paymentPostDate": trans_date.strftime("%Y-%m-%d") if trans_date else None,
                        "paymentAmount": str(amount_float),  # ← Reversed (negative)
                        "paymentTenderTypeRef": None,
                        "balanceAfterPayment": "",
                        "txnSortDate": row.get('TRANSACTION_DATE_TIME', '') if row.get('TRANSACTION_DATE_TIME') else None,
                        "paymentTypeFlag": "PS",  # ← Original payment
                        "cancelReasonCode": None,
                        "cancelReasonDesc": None,
                        "ftFreezeDateTime": "",
                        "sourceSystem": "SQL_OAPY_BSC_PAIR",
                    }
                    sql_account_map[acct_id]["paymentTenders"].append(ps_entry)
                    logging.info(
                        "[ENRICHMENT][SQL_PAYMENT_ADD] account_id=%s paymentTenderId=%s paymentTypeFlag=%s tender_type=%s amount=%s cancel_reason=%s cancelled=%s source=%s",
                        acct_id,
                        ps_entry.get("paymentTenderId"),
                        ps_entry.get("paymentTypeFlag"),
                        ps_entry.get("paymentTenderType"),
                        ps_entry.get("paymentAmount"),
                        ps_entry.get("cancelReasonCode"),
                        False,
                        ps_entry.get("sourceSystem"),
                    )
                    
                    # === Create PX entry (reversed amount, positive) ===
                    px_entry = {
                        "paymentTenderId": row.get('TRANSACTION_ID'),
                        "paymentTenderType": "OAPY",
                        "paymentTxnDate": trans_date.strftime("%Y-%m-%d") if trans_date else None,
                        "paymentPostDate": trans_date.strftime("%Y-%m-%d") if trans_date else None,
                        "paymentAmount": str(reversed_amount),  # ← Original (positive)
                        "paymentTenderTypeRef": None,
                        "balanceAfterPayment": "",
                        "txnSortDate": row.get('TRANSACTION_DATE_TIME', ''),
                        "paymentTypeFlag": "PX",  # ← Cancellation
                        "cancelReasonCode": "BSC",
                        "cancelReasonDesc": "Transfer Payment due to Bill Segment cancellation",
                        "ftFreezeDateTime": "",
                        "sourceSystem": "SQL_OAPY_BSC_PAIR",
                    }
                    # px_entry has cancelReasonCode="BSC" — cancelled payments are excluded from sql_account_map
                    logging.info(
                        "[ENRICHMENT][SQL_PAYMENT_SKIP_CANCELLED] account_id=%s paymentTenderId=%s paymentTypeFlag=%s tender_type=%s amount=%s cancel_reason=%s source=%s",
                        acct_id,
                        px_entry.get("paymentTenderId"),
                        px_entry.get("paymentTypeFlag"),
                        px_entry.get("paymentTenderType"),
                        px_entry.get("paymentAmount"),
                        px_entry.get("cancelReasonCode"),
                        px_entry.get("sourceSystem"),
                    )
                    
            
                # === CAPTURE OTHER OAPY (no BSC cancel reason) ===
                if tender_type == 'OAPY' and cancelReasonCode_ != 'BSC':
                    try:
                        reversed_amount = str(-safe_float(row.get('AMOUNT', 0.0)))
                    except ValueError:
                        reversed_amount = "0.0"
                    
                    trans_date = get_cached_date(row.get("TRANSACTION_DATE"), date_cache)
                    sql_account_map[acct_id]['adjustments'].append({
                        "adjustmentId": row.get('TRANSACTION_ID'),
                        "adjustmentType": 'OAPY',
                        "adjustmentTransactionDate": trans_date.strftime("%Y-%m-%d") if trans_date else None,
                        "adjustmentAmt": reversed_amount,
                        "txnSortDate": row.get('TRANSACTION_DATE_TIME', ''),
                        "adjustmentTypeFlag": "AD",
                        "adjReason": row.get('ADJUSTMENT_REASON', ''),
                        "cancelReasonCode": row.get('CANCEL_REASON_CODE', '').strip(),
                        "cancelReasonDesc": row.get('CANCEL_REASON_DESC', ''),
                        "balanceAfterAdjustment": row.get('BALANCE_AFTER_ADJ', '')
                    })
            
            # Fill remaining adjustments data
            for row in adjustment_data:
                if not isinstance(row, dict):
                    continue
                acct_id = row.get("BILLING_ACCT_ID")
                if not acct_id:
                    continue

                try:
                    amount = safe_float(row.get('AMOUNT', 0.0))
                except (ValueError, TypeError):
                    amount = 0.0
                
                adj_date = get_cached_date(row.get("ADJ_DATE"), date_cache)
                adj_type = safe_str(row.get("ADJ_TYPE", "")).upper()
                if adj_type in excluded_adjustment_types:
                    continue  # Skip excluded adjustment types
                else:
                    sql_account_map[acct_id]["adjustments"].append({
                        "adjustmentId": row.get("ADJ_ID"),
                        "adjustmentType": adj_type,
                        "adjustmentTransactionDate": adj_date.strftime("%Y-%m-%d") if adj_date else None,
                        "adjustmentAmt": str(amount),
                        "txnSortDate": adj_date.strftime("%Y-%m-%d %H:%M:%S") if adj_date else None, 
                        "adjustmentTypeFlag": "AD",
                        "adjReason": row.get("REASON_DESC", ""),
                        "cancelReasonCode": safe_str(row.get("CANCEL_REASON_CODE", "")).upper(),
                        "cancelReasonDesc": "",
                        "balanceAfterAdjustment": ""
                    })

    di_billing_json = add_sql_only_accounts(di_billing_json, sql_account_map)

    # If DI Billing JSON is still empty, construct directly from SQL data
    if not di_billing_json:
        logging.info("DI Billing JSON is empty. Constructing from SQL data only.")
        di_billing_json = []

        for acct_id, sql_entry in sql_account_map.items():
            di_billing_json.append({
                "ormbAccountId": acct_id,
                "accountFTSummary": {
                    "invoicePeriods": sql_entry.get("invoicePeriods", []),
                    "paymentTenders": sql_entry.get("paymentTenders", []),
                    "adjustments": sql_entry.get("adjustments", [])
                }
            })

        return di_billing_json, False

    di_billing_json = merge_sql_data_into_di_accounts(
        di_billing_json,
        sql_account_map,
        excluded_adjustment_types,
        date_cache,
        sql_cancelled_only_map,
    )

    logging.info(f"[ENRICHMENT] Final enriched JSON contains {len(di_billing_json)} accounts with all transaction data")
    
    # === STEP 3: Filter canceled accounts AFTER SQL merge ===
    logging.info("[ENRICHMENT] Filtering canceled accounts after SQL merge...")
    di_billing_json = filter_cancelled_accounts(
        di_billing_json,
        cancelled_subgroup_ids
    )

    isCancelled = False
    if not di_billing_json:
        isCancelled = True
        logging.warning("[ENRICHMENT] All accounts were filtered out as cancelled after SQL merge")

    return di_billing_json, isCancelled


@mcp.tool()
async def billing_workflow_tool(
    nuid: str,
    smart_note_id: str,
    mrn: str,
    rmrn: str,
    region_code: str,
    toDate: str,
    fromDate: str,
    older_than_three_years: str,
    cancelled_subgroup_ids: list[str]
) -> str:
    """
    MCP tool wrapping billing workflow with fallback for older data.

    Args:
        nuid (str): user ID
        mrn (str): member MRN
        rmrn (str): RMRN
        region_code (str): region
        toDate (str): upper date limit
        fromDate (str): lower date limit
        older_than_three_years (str): whether the earliest coverage is > 3 years

    Returns:
        str: Final billing summary message
    """
    
    try:
        fromDate_calc = set_from_date(toDate)  

        # get billing data
        di_json = await get_billing_data_for_sql(nuid, smart_note_id, mrn, region_code, toDate, fromDate_calc)

        if not di_json:
            logging.warning("Billing service returned empty data, returning empty summary")
            return json.dumps({
                "membershipLineOfBusiness": "",
                "billing_summary": "Something went wrong retrieving billing data. Please try again later.",
                "isCancelled": False
            })

        if not isinstance(di_json, dict):
            raise ToolException("Billing service returned invalid data")

        billing_accounts = safe_list(di_json.get("subscriber", {}).get("billingAccounts"))
        statements = safe_list(di_json.get("subscriber", {}).get("statements"))

        # Load subgroup → coverage map saved by the router during eligibility processing
        subgroup_coverage_map = {}
        try:
            loaded = load_from_blob(
                user_id=nuid,
                smart_note_id=smart_note_id,
                blob_prefix="case360_smartnote_memory/subgroup_coverage_map",
            )
            if isinstance(loaded, dict):
                subgroup_coverage_map = loaded
                logging.info(
                    "[BILLING] Loaded subgroup_coverage_map with %d subgroup(s) for coverage-aware account identifier selection",
                    len(subgroup_coverage_map),
                )
            else:
                logging.warning("[BILLING] subgroup_coverage_map blob missing or invalid — falling back to first candidate")
        except Exception as _e:
            logging.warning("[BILLING] Could not load subgroup_coverage_map from blob: %s", _e)

        # === Extract membershipLineOfBusiness from FIRST billing account ===
        membership_lob = ""
        if billing_accounts:
            lob_set = set()
            for acct in billing_accounts:
                raw_lob = (acct.get("membershipLineOfBusiness") or "").strip()
                if raw_lob == "INDON":
                    lob_set.add("INDON")
                elif raw_lob == "INDOFF":
                    lob_set.add("INDOFF")

            if "INDON" in lob_set and "INDOFF" in lob_set:
                membership_lob = "Individual On and Off-Exchange"
            elif "INDON" in lob_set:
                membership_lob = "Individual On-Exchange"
            elif "INDOFF" in lob_set:
                membership_lob = "Individual Off-Exchange"
            else:
                raw_lob = (billing_accounts[0].get("membershipLineOfBusiness") or "").strip()
                membership_lob = raw_lob or "Unknown"

            logging.info(f"[BILLING] LOBs across all accounts: {lob_set} → {membership_lob}")


        # enrich the billing data with SQL
        enriched, isCancelled = await enrich_di_billing_data_with_sql(
            user_id=nuid,
            di_billing_json=billing_accounts,
            di_statements=statements,
            mrn=rmrn,
            region_code=region_code,
            fromDate=fromDate_calc,
            toDate=toDate,
            cancelled_subgroup_ids=cancelled_subgroup_ids,
            subgroup_coverage_map=subgroup_coverage_map,
        )
        
        # === Load and merge eligibility data for coverage periods ===
        try:
            eligibility_cache = load_from_blob(
                user_id=nuid,
                smart_note_id=smart_note_id,
                blob_prefix="case360_smartnote_memory/eligibility_json_cache"
            )
            
            if eligibility_cache:
                # Parse eligibility data - it may be a list of JSON strings or list of dicts
                eligibility_records = []
                
                if isinstance(eligibility_cache, list):
                    for item in eligibility_cache:
                        if isinstance(item, str):
                            try:
                                parsed = json.loads(item)
                                if isinstance(parsed, dict):
                                    eligibility_records.append(parsed)
                                elif isinstance(parsed, list):
                                    eligibility_records.extend(parsed)
                            except json.JSONDecodeError:
                                continue
                        elif isinstance(item, dict):
                            eligibility_records.append(item)
                elif isinstance(eligibility_cache, dict):
                    eligibility_records = [eligibility_cache]
                
                if eligibility_records:
                    logging.info(f"[BILLING] Loaded {len(eligibility_records)} eligibility records from cache")
                    enriched = merge_eligibility_into_billing_accounts(enriched, eligibility_records)
                else:
                    logging.info("[BILLING] No eligibility records found in cache")
            else:
                logging.info("[BILLING] No eligibility cache found - coverage periods will not be available")
        except Exception as elig_ex:
            logging.warning(f"[BILLING] Failed to load/merge eligibility data: {elig_ex}")
            # Continue without eligibility - coverage periods just won't show
        
        # Save enriched data to blob
        save_to_blob(nuid, smart_note_id, enriched, blob_prefix="case360_smartnote_memory/billing_json_cache")

        # Determine and save the primary billing account (latest-subgroup-coverage winner)
        # so reinstatement_api.py can reference the correct account ID deterministically.
        try:
            primary_account = get_primary_billing_account(enriched, subgroup_coverage_map)
            if primary_account:
                save_to_blob(
                    nuid,
                    smart_note_id,
                    primary_account,
                    blob_prefix="case360_smartnote_memory/primary_billing_account",
                )
        except Exception as _pe:
            logging.warning("[BILLING] Could not save primary_billing_account blob: %s", _pe)

        # Create state and extract final billing data
        dummy_state = ComplexState({
            "billing_json": enriched,
            "member_mrn": rmrn,
            "region_code": region_code,
            "toDate": toDate,
            "fromDate": fromDate_calc
        })

       

        # Extract and format billing data for display
        final_state = await extract_billing_data(fromDate, toDate, nuid, smart_note_id).ainvoke(dummy_state)
        # return final_state["messages"]
        # Return JSON with both LOB and billing summary
        return json.dumps({
            "membershipLineOfBusiness": membership_lob,
            "billing_summary": final_state["messages"],
            "isCancelled": isCancelled
        })
        
    except Exception as e:
        logging.exception("Exception in billing_workflow_tool")
        raise ToolException(f"Error during billing workflow: {e}")


if __name__ == "__main__":
    logging.info("Starting MCP Server for Billing...")
    mcp.run(transport="stdio")
