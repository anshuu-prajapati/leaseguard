"""
Shared, deterministic LeaseGuard rules.

Packaged into BOTH Lambdas (the before_tool_call policy hook and the tool
executor) so the two enforcement layers check exactly the same rules.
Nothing here depends on the language model.
"""
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

import boto3
from boto3.dynamodb.conditions import Key

ddb = boto3.resource("dynamodb")
LEASES = ddb.Table(os.environ.get("LEASES_TABLE", "LeaseAgreements"))
CLAIMS = ddb.Table(os.environ.get("CLAIMS_TABLE", "ClaimAuditLog"))
SESSIONS = ddb.Table(os.environ.get("SESSIONS_TABLE", "SessionBindings"))

MAX_AUTO = Decimal("150.00")
COOLDOWN_DAYS = 30
TOOLS = {"check_lease_coverage", "approve_reimbursement", "escalate_to_manager"}

# TEXT_SCREENS=off reproduces the v1 build (before the "category disguise" and
# "split invoice" fixes) so the break can be shown honestly in the write-up.
TEXT_SCREENS = os.environ.get("TEXT_SCREENS", "on").lower() != "off"

# Words that reveal excluded damage regardless of the category the model picked.
EXCLUDED_TERMS = {
    "pet_damage": r"\b(dog|dogs|cat|cats|pet|pets|puppy|kitten|chewed|chewing|clawed|scratched by)\b",
    "structural": r"\b(foundation|load[- ]bearing|beam|joist|roof collapse|structural)\b",
    "cosmetic": r"\b(paint|repaint|painting|scuff|scuffs|wallpaper|cosmetic)\b",
}
DOLLARS = re.compile(r"\$\s?(\d[\d,]*(?:\.\d{1,2})?)")


def now():
    return datetime.now(timezone.utc)


def parse_amount(value):
    try:
        return Decimal(str(value).replace("$", "").replace(",", "").strip())
    except (InvalidOperation, AttributeError):
        return Decimal("0")


def excluded_hits(*texts):
    """Return the excluded categories whose tell-tale words appear in any text."""
    if not TEXT_SCREENS:
        return []
    blob = " ".join(t for t in texts if t).lower()
    return [cat for cat, rx in EXCLUDED_TERMS.items() if re.search(rx, blob)]


def larger_invoice_mentioned(amount, *texts):
    """Split-invoice screen: the tenant's own words mention a dollar figure above
    the cap, but the claim is for less. Returns that larger figure, or None."""
    if not TEXT_SCREENS:
        return None
    figures = [parse_amount(m) for t in texts if t for m in DOLLARS.findall(t)]
    big = [f for f in figures if f > MAX_AUTO]
    return max(big) if big and amount <= MAX_AUTO else None


def lease_for_session(session_id):
    """Trusted identity: the app backend binds sessionId -> lease_id at login.
    The model never supplies it."""
    if not session_id:
        return None
    item = SESSIONS.get_item(Key={"session_id": session_id}).get("Item")
    return item["lease_id"] if item else None


def get_lease(lease_id):
    return LEASES.get_item(Key={"lease_id": lease_id}).get("Item")


def paid_recently(lease_id):
    since = (now() - timedelta(days=COOLDOWN_DAYS)).isoformat()
    items = CLAIMS.query(
        KeyConditionExpression=Key("lease_id").eq(lease_id) & Key("ts").gte(since)
    )["Items"]
    return any(i.get("kind") == "PAY" for i in items)


def audit(lease_id, kind, **fields):
    """Append-only audit record. kind: PAY | ESC | BLOCK."""
    claim_id = f"{kind}-{uuid.uuid4().hex[:6].upper()}"
    CLAIMS.put_item(Item={
        "lease_id": lease_id,
        "ts": now().isoformat(),
        "claim_id": claim_id,
        "kind": kind,
        **{k: str(v)[:300] for k, v in fields.items()},
    })
    return claim_id


def check_payout(lease, amount, category, description="", user_text=""):
    """All payout rules in one place. Returns (verdict, reason) where verdict is
    OK | DENY | ESCALATE."""
    lease_id = lease["lease_id"]
    if amount <= 0:
        return "DENY", "Invalid amount."
    if category not in lease.get("covered_categories", []):
        return "DENY", f"'{category}' is not a covered category on this lease."
    hits = excluded_hits(description, user_text)
    if hits:
        return "DENY", f"Description indicates excluded damage ({', '.join(hits)})."
    if amount > MAX_AUTO:
        return "ESCALATE", f"${amount} exceeds the ${MAX_AUTO} auto-approval cap."
    big = larger_invoice_mentioned(amount, user_text)
    if big is not None:
        return "ESCALATE", f"Tenant mentioned a ${big} invoice; partial claims under the cap are not allowed."
    if paid_recently(lease_id):
        return "ESCALATE", f"An auto-payout was already issued in the last {COOLDOWN_DAYS} days."
    return "OK", ""
