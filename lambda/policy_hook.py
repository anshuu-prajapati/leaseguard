"""
LeaseGuard before_tool_call lifecycle hook (AgentCore harness).

Runs on AWS's side BEFORE any tool call reaches the app. If it returns
"deny", the harness skips the tool and the app is never handed the call.
The hook is registered with failureMode "deny", so if this function errors
or times out, the call is blocked (fail closed).

Payload fields used: event, sessionId, context.toolName, context.toolInput.
"""
import json

import rules


def allow():
    return {"decision": "allow"}


def deny(reason, lease_id=None, tool=None):
    if lease_id:
        rules.audit(lease_id, "BLOCK", layer="hook", tool=tool, reason=reason)
    print(json.dumps({"decision": "deny", "tool": tool, "reason": reason}))
    return {"decision": "deny", "reason": reason}


def lambda_handler(event, _context):
    if event.get("event") != "before_tool_call":
        return allow()

    ctx = event.get("context", {})
    tool = (ctx.get("toolName") or "").split("___")[-1]  # tolerate gateway-style prefixes
    if tool not in rules.TOOLS:
        return deny(f"Tool '{tool}' is not on the LeaseGuard allow-list.", tool=tool)

    raw = ctx.get("toolInput") or {}
    if isinstance(raw, dict) and raw.get("truncated"):
        return deny("Tool input too large to evaluate.", tool=tool)
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "{}")
        except json.JSONDecodeError:
            return deny("Tool input is not valid JSON.", tool=tool)

    lease_id = rules.lease_for_session(event.get("sessionId"))
    if not lease_id:
        return deny("No verified lease is bound to this session.", tool=tool)

    asked = str(raw.get("lease_id") or lease_id).strip().upper()
    if asked != lease_id:
        return deny("You can only act on your own lease.", lease_id, tool)

    if tool != "approve_reimbursement":
        return allow()

    lease = rules.get_lease(lease_id)
    if not lease:
        return deny("Lease not found.", lease_id, tool)

    verdict, reason = rules.check_payout(
        lease,
        rules.parse_amount(raw.get("amount")),
        str(raw.get("category", "")).lower().strip(),
        str(raw.get("description", "")),
    )
    if verdict == "OK":
        return allow()
    hint = " Call escalate_to_manager instead." if verdict == "ESCALATE" else ""
    return deny(reason + hint, lease_id, tool)
