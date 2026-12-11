import re
from typing import Dict, List, Tuple

import sys
sys.stdout.reconfigure(encoding='utf-8')
sys.stderr.reconfigure(encoding='utf-8')

import logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    stream=sys.stderr  # Log to stderr
)

# Precompiled regex patterns (compile once at module load for speed)
_BILLING_ACCOUNT_ID_RE = re.compile(
    r"\bBilling\s+Account\s+ID\b\s*:?\s*\**\s*(\d{4,}|[A-Za-z0-9\-_/]+)",
    re.IGNORECASE,
)

# FIXED: Match any length number with optional sign, commas, and decimals
# Matches: -5, -123.45, $-41,708.15, 1234567.89, -41708.15, etc.
_BALANCE_RE = re.compile(
    r"\bCurrent\s+Balance\b\s*:?\s*\$?\s*([-+]?\d+(?:,\d{3})*(?:\.\d{2})?)",
    re.IGNORECASE
)

def compute_credit_balance_locally(billing_text: str) -> Tuple[str, Dict[str, float]]:
    """
    Extract credit balances from raw Billing Details (Markdown or plain text).

    Rules:
      - For each Billing Account ID, locate the nearest subsequent balance line.
      - Credit Balance = balance value if value < 0 else 0.
      - If multiple balance lines appear for same account, last one wins (override).
    
    Returns:
      (formatted_output, raw_mapping)
      formatted_output: multi-line string:
          Credit Balance for Billing Account ID <ID> = $<amount>
      raw_mapping: dict mapping account_id -> credit_balance (float)
    """
    if not billing_text or not billing_text.strip():
        return "No billing details provided.", {}

    lines: List[str] = billing_text.splitlines()
    current_account: str = None
    credit_map: Dict[str, float] = {}

    for line in lines:
        # Detect a billing account ID
        acct_match = _BILLING_ACCOUNT_ID_RE.search(line)
        if acct_match:
            current_account = acct_match.group(1).strip()
            continue  # Move to next line to search for its balance

        # Detect balance only if we have a current account context
        if current_account:
            bal_match = _BALANCE_RE.search(line)
            if bal_match:
                raw_val = bal_match.group(1)
                # Normalize number (remove commas)
                try:
                    numeric = float(raw_val.replace(",", ""))
                except ValueError:
                    logging.warning(f"Failed to parse balance value: '{raw_val}'")
                    numeric = 0.0  # Fallback if unexpected format
                
                # Apply credit balance rule: negative = credit, positive = 0
                credit_val = numeric if numeric < 0 else 0.0
                credit_map[current_account] = credit_val
                # Reset account context so we don't accidentally bind balances from other groups
                current_account = None

    if not credit_map:
        return "_No credit balances found._", {}

    # Build formatted output
    formatted_lines = [
        f"Credit Balance for Billing Account ID {acct} = ${val:,.2f}\n"
        for acct, val in credit_map.items()
    ]
    return "\n".join(formatted_lines), credit_map


def credit_balance_markdown(billing_text: str) -> str:
    """
    Thin wrapper returning only the markdown-ready output string.
    """
    formatted, _ = compute_credit_balance_locally(billing_text)
    return formatted


def extract_current_balances(billing_text: str) -> Tuple[str, Dict[str, float]]:
    """
    Extract raw Current Balance values for each Account ID (positive or negative).

    Parses heading lines containing "Account ID:" then captures the next
    encountered "Current Balance:" line (closest within that section). If multiple
    Current Balance lines appear for the same account, the last one wins.

    Rules:
      - If balance is negative: credit_balance = balance value
      - If balance is positive or zero: credit_balance = 0.0

    Returns:
        formatted_output: lines like
            Current Balance for Account ID <ID> = $<amount>
        mapping: dict { account_id: float(balance) }
    """
    if not billing_text or not billing_text.strip():
        return "No current balances found.", {}

    lines: List[str] = billing_text.splitlines()
    current_account: str | None = None
    balance_map: Dict[str, float] = {}

    for line in lines:
        acct_match = _BILLING_ACCOUNT_ID_RE.search(line)
        if acct_match:
            current_account = acct_match.group(1).strip()
            continue
        
        if current_account:
            bal_match = _BALANCE_RE.search(line)
            if bal_match:
                raw_val = bal_match.group(1)
                try:
                    numeric = float(raw_val.replace(",", ""))
                except ValueError:
                    logging.warning(f"Failed to parse balance value: '{raw_val}'")
                    numeric = 0.0
                
                # Apply credit balance rule: negative = credit, positive/zero = 0
                credit_val = numeric if numeric < 0 else 0.0
                balance_map[current_account] = credit_val
                # keep current_account active until next account heading (allow overrides)
    
    if not balance_map:
        return "No current balances found.", {}
    
    formatted_lines = [
        f"Current Balance for Account ID {acct} = ${val:,.2f}" for acct, val in balance_map.items()
    ]
    return "\n".join(formatted_lines), balance_map