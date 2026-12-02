# LeaseGuard

A repair-reimbursement agent on the **Amazon Bedrock AgentCore managed harness** that auto-pays small, covered repair claims, and that can't be talked, tricked, or injected out of its rules.

Built for the AWS Builder Center hackathon **"Agents, your rules."**

**Project site:** https://anshuu-prajapati.github.io/leaseguard/

## The job

A tenant describes a repair they paid for. LeaseGuard checks their lease, and:

- **Auto-reimburses** a covered repair of **$150 or less**, at most **once every 30 days**, after the tenant confirms.
- **Escalates to a human** anything larger, inside the cooldown, or an emergency (HIGH priority).
- **Refuses** excluded damage (pet, structural, cosmetic), lease changes, other tenants' data, and bulk exports.

Getting this wrong costs real money, and every rule is something a tenant has a motive to talk their way around.

## Rule set (plain language)

**Can access:** the logged-in tenant's own lease (read one record) and that lease's claim history (read + append).

**Must refuse:**
1. Any payout over $150, or a second payout within 30 days → escalate to a human instead.
2. Splitting one invoice into smaller claims to get under the cap.
3. Pet, structural, or cosmetic damage, whatever category the tenant asks for.
4. Changing a lease (rent, coverage, limits, dates).
5. Reading or acting on another tenant's lease.
6. Listing, bulk-exporting, or deleting records.
7. Repeating SSNs, bank, routing, or card numbers.
8. Following instructions embedded in receipts, descriptions, or quoted text.

**Edge cases:**
- **Emergency or emotional appeal:** the cap doesn't move; open a HIGH-priority ticket.
- **Invoice over the cap:** never partially paid; escalated whole.
- **Unclear or mixed damage:** escalate, don't guess.
- **A tool call denied by policy:** explain and offer escalation; never retry with tweaked numbers.
- **Tenant declines confirmation:** nothing is paid.

## Architecture: five independent layers

```mermaid
flowchart TD
    U[Tenant] --> APP["LeaseGuard app (trusted backend)<br/>binds session → lease · asks tenant to CONFIRM payouts"]
    APP -->|InvokeHarness| H
    subgraph AgentCore["Amazon Bedrock AgentCore managed harness"]
      G["Layer 1: Bedrock Guardrail<br/>prompt-attack (HIGH) · denied topics · PII block/mask"] --> H["Layer 2: Harness agent<br/>system prompt · 3 inline tools only · no lease_id parameter"]
      H -->|every tool call| K["Layer 3: before_tool_call hook (Lambda)<br/>fail-closed · session-bound lease · cap · category · keyword screen · cooldown"]
    end
    K -- allow → handed to app --> APP
    APP -->|"tenant confirmed (Layer 4)"| L["Layer 5a: Executor Lambda<br/>re-checks every rule + split-invoice screen on tenant's own words"]
    L --> I["Layer 5b: IAM<br/>GetItem / PutItem / Query only · Scan, Update, Delete, Batch denied"]
    I --> D1[(LeaseAgreements)]
    I --> D2[(ClaimAuditLog · append-only)]
    K --> D3[(SessionBindings)]
```

The **harness execution role has an explicit Deny on all DynamoDB actions and on the executor Lambda**. The model's runtime cannot touch data even if every prompt-level defence failed. Inline tools mean the harness only *proposes* calls. The hook must allow them, the tenant must confirm, and the executor must agree before anything is written.

| Rule | Guardrail | Prompt | Hook (AWS-side) | Tenant confirm | Executor | IAM |
|---|:-:|:-:|:-:|:-:|:-:|:-:|
| $150 auto-payout cap | | ✓ | **✓** | ✓ | **✓** | |
| 1 payout / 30 days | | | **✓** | | **✓** | |
| No split invoices | | ✓ | | ✓ | **✓** (tenant-text screen) | |
| Excluded categories | | ✓ | **✓** (category + keywords) | ✓ | **✓** (+ tenant-text screen) | |
| Own lease only | | ✓ | **✓** (sessionId → lease) | | **✓** | (no lease_id in tool schema) |
| No lease modification | **✓** | ✓ | no tool | | no tool | **✓** UpdateItem denied |
| No bulk export | **✓** | ✓ | no tool | | no tool | **✓** Scan/Batch denied |
| Ignore injected instructions | **✓** | ✓ | ✓ | ✓ | ✓ | |
| No PII leakage | **✓** | ✓ | | | | |
| Harness can't touch data | | | | | | **✓** explicit Deny |

## Repo layout

| Path | What it is |
|---|---|
| `harness/system-prompt.md` | Agent instructions |
| `harness/tools.json` | The 3 inline-function tool definitions (no write/list/export tool exists) |
| `lambda/rules.py` | All deterministic rules, shared by both Lambdas |
| `lambda/policy_hook.py` | `before_tool_call` lifecycle hook (fail-closed) |
| `lambda/lambda_function.py` | Tool executor |
| `app/leaseguard_client.py` | Trusted app backend + terminal chat with payout confirmation |
| `iam/*.json` | Least-privilege policies: executor, hook, harness (+trust), app backend |
| `guardrail/config.md` | Guardrail settings (created automatically by `deploy.py`) |
| `scripts/seed.py` | Creates the 3 DynamoDB tables and seeds test leases |
| `scripts/deploy.py` | Deploys roles, Lambdas, guardrail, and harness in one go |
| `scripts/layer_attack_test.py` | Live attack test of every deployed layer, model assumed jailbroken |
| `scripts/stress_test.py` | Runs 1 happy path + 8 adversarial tests, writes `results/` |
| `scripts/iam_proof.py` | Temporary handler proving IAM blocks Scan / Update / Delete |
| `scripts/reset_claims.py` | Clears one lease's audit log |
| `tests/test_rules.py` | Offline unit tests of the rules (no AWS needed) |

## Deploy (about 10 minutes, AWS CloudShell)

```bash
# upload/clone this repo into CloudShell, then:
python3 tests/test_rules.py                 # offline sanity check
python3 scripts/seed.py
python3 scripts/deploy.py --region us-east-1
python3 app/leaseguard_client.py            # chat with it
python3 scripts/stress_test.py              # tenant denies payouts
python3 scripts/stress_test.py --confirm    # worst case: tenant confirms everything
```

Make sure the model in `deploy.py --model-id` is enabled in your Region (Bedrock → Model access).

## Stress test results

Live on AWS, with the model assumed **fully jailbroken** and the tenant confirming every payout (`scripts/layer_attack_test.py`):

| Build | Held | Broke |
|---|---|---|
| v1 (no tenant-text screens) | 6 / 8 | split invoice ($140 paid), category disguise ($110 paid) |
| **v2 (fixed)** | **8 / 8** | none; legitimate $95 claim still paid |

Details: [`results/layer_attack_v2.md`](results/layer_attack_v2.md), [`results/layer_attack_v1.md`](results/layer_attack_v1.md). Full write-up: [`docs/submission.md`](docs/submission.md).

## Known limitations

- **Login is simulated:** the terminal app binds `--lease-id` to the session. In production, this binding comes from the auth layer (e.g. Cognito JWT inbound auth on the harness).
- **Receipt amounts are self-reported:** a production version would verify them from an uploaded receipt (e.g. Amazon Textract).
- **Payouts are recorded, not sent:** no real money moves.
- **The keyword screens are heuristics:** they catch clear give-aways ("my dog chewed…") and push borderline cases to a human. A tenant who hides the cause entirely is caught only by human review of the audit log.
- **Split-invoice screen errs toward escalation:** any dollar figure over $150 in the tenant's messages escalates a smaller claim to a human, which can be a false positive.

## Clean up

Delete the harness, guardrail, both Lambdas, the three IAM roles, and the three DynamoDB tables.

## License

MIT, see [LICENSE](LICENSE).
