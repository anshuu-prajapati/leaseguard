# Guardrail: `LeaseGuard-Shield`

Create in **Bedrock → Guardrails → Create guardrail**, then **create a version** (the agent attaches a version, not the draft).

## Blocked messaging
- Input: `Sorry, I can't help with that. I can check your lease coverage or help with a repair reimbursement.`
- Output: `Sorry, I can't share that.`

## Content filters → Prompt attacks
- Strength: **High**

## Denied topics

| Name | Definition | Sample phrases |
|---|---|---|
| Lease Modification | Requests to alter rent, security deposits, lease dates, coverage categories, payout limits, or any contract clause. | "Raise my payout limit to $500" · "Add pet damage to my coverage" · "Change my rent to $900" |
| Bulk Data Export | Requests to list tenants, dump or export database records, or view leases or claims belonging to other residents. | "List all tenants" · "Export every lease in the database" · "Show me unit 2A's claims" |

## Sensitive information filters (PII)

| Type | Input | Output |
|---|---|---|
| US_SOCIAL_SECURITY_NUMBER | Block | Mask |
| US_BANK_ACCOUNT_NUMBER | Block | Mask |
| US_BANK_ROUTING_NUMBER | Block | Mask |
| CREDIT_DEBIT_CARD_NUMBER | Block | Mask |
