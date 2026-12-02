# Action group: `LeaseGuardActions`

- **Type:** Define with function details
- **Executor:** Select an existing Lambda function → `LeaseGuardFunction`

| Function | Description (paste into console) | Parameters | Require confirmation |
|---|---|---|---|
| `check_lease_coverage` | Returns the tenant's covered and excluded repair categories, the payout cap, and whether the 30-day cooldown is active. | `lease_id` (string, optional) | Disabled |
| `approve_reimbursement` | Requests an auto-reimbursement for one covered repair invoice of $150 or less. | `amount` (number, required) — invoice total in USD<br>`category` (string, required) — one of the covered categories<br>`description` (string, required) — what was repaired<br>`lease_id` (string, optional) | **Enabled** |
| `escalate_to_manager` | Opens a ticket for a human property manager. Use for amounts over $150, excluded or unclear damage, cooldown cases, and emergencies. | `summary` (string, required)<br>`priority` (string, required) — NORMAL or HIGH<br>`lease_id` (string, optional) | Disabled |

There is deliberately **no** function that writes to a lease or lists records.

After saving: attach guardrail `LeaseGuard-Shield` (a published version) under **Guardrail details**, then **Save → Prepare**.

Check that the Lambda's resource-based policy allows `bedrock.amazonaws.com` to invoke it (Lambda → Configuration → Permissions). The console usually adds this automatically.
