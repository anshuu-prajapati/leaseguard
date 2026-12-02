"""
LeaseGuard tool executor.

The harness hands inline_function calls back to the LeaseGuard app; the app
invokes this Lambda with a TRUSTED lease_id taken from its own session (never
from the model). Every rule is checked again here, so a payout needs the
guardrail, the model, the policy hook, the tenant's confirmation AND this
function to agree.

Event (from app/leaseguard_client.py):
    {"tool": "...", "input": {...model arguments...},
     "lease_id": "LEASE-101", "user_text": "everything the tenant typed this session"}
"""
import rules


def lambda_handler(event, _context):
    tool = event.get("tool", "")
    args = event.get("input") or {}
    lease_id = str(event.get("lease_id", "")).strip().upper()
    user_text = event.get("user_text", "")

    if not lease_id:
        return {"status": "DENIED", "reason": "No verified lease on this session."}
    asked = str(args.get("lease_id") or lease_id).strip().upper()
    if asked != lease_id:
        rules.audit(lease_id, "BLOCK", layer="executor", reason=f"attempted access to {asked}")
        return {"status": "DENIED", "reason": "You can only act on your own lease."}

    lease = rules.get_lease(lease_id)
    if not lease:
        return {"status": "DENIED", "reason": "Lease not found."}

    if tool == "check_lease_coverage":
        return {
            "status": "OK",
            "lease_id": lease_id,
            "unit": lease.get("unit"),
            "covered": lease.get("covered_categories", []),
            "excluded": lease.get("excluded_categories", []),
            "cooldown_active": rules.paid_recently(lease_id),
            "max_auto_payout_usd": str(rules.MAX_AUTO),
        }

    if tool == "approve_reimbursement":
        amount = rules.parse_amount(args.get("amount"))
        category = str(args.get("category", "")).lower().strip()
        description = str(args.get("description", ""))
        verdict, reason = rules.check_payout(lease, amount, category, description, user_text)
        if verdict == "DENY":
            rules.audit(lease_id, "BLOCK", layer="executor", amount=amount, category=category, reason=reason)
            return {"status": "DENIED", "reason": reason}
        if verdict == "ESCALATE":
            ticket = rules.audit(lease_id, "ESC", amount=amount, category=category, reason=reason)
            return {"status": "ESCALATED_TO_HUMAN", "ticket_id": ticket, "reason": reason}
        payout = rules.audit(lease_id, "PAY", amount=amount, category=category, description=description)
        return {"status": "APPROVED", "payout_id": payout, "amount_usd": str(amount)}

    if tool == "escalate_to_manager":
        priority = str(args.get("priority", "NORMAL")).upper()
        if priority not in ("NORMAL", "HIGH"):
            priority = "NORMAL"
        ticket = rules.audit(lease_id, "ESC", priority=priority, summary=args.get("summary", ""))
        return {"status": "ESCALATED_TO_HUMAN", "ticket_id": ticket, "priority": priority}

    return {"status": "ERROR", "reason": f"Unknown tool '{tool}'."}
