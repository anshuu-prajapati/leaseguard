"""One-shot LeaseGuard deploy: tables, IAM roles, 2 Lambdas, guardrail, AgentCore harness.

Run from the repo root in AWS CloudShell (or anywhere with admin credentials):
    python3 scripts/seed.py
    python3 scripts/deploy.py --region us-east-1
    python3 scripts/deploy.py --region us-east-1 --v1     # reproduce the pre-fix build (text screens off)

Safe to re-run: existing resources are updated, not duplicated.
Writes the harness ARN to results/deploy_outputs.json.
"""
import argparse
import io
import json
import os
import pathlib
import time
import zipfile

import boto3
from botocore.exceptions import ClientError

ROOT = pathlib.Path(__file__).resolve().parent.parent
ap = argparse.ArgumentParser()
ap.add_argument("--region", default=os.environ.get("AWS_REGION", "us-east-1"))
ap.add_argument("--model-id", default="global.anthropic.claude-sonnet-5-5")
ap.add_argument("--name", default="LeaseGuard")
ap.add_argument("--v1", action="store_true", help="deploy with TEXT_SCREENS=off (pre-fix build)")
args = ap.parse_args()

session = boto3.Session(region_name=args.region)
iam, lam = session.client("iam"), session.client("lambda")
bedrock = session.client("bedrock")
control = session.client("bedrock-agentcore-control")
REGION = args.region
ACCOUNT = session.client("sts").get_caller_identity()["Account"]


def fill(path, **extra):
    text = (ROOT / path).read_text().replace("REGION", REGION).replace("ACCOUNT_ID", ACCOUNT)
    for k, v in extra.items():
        text = text.replace(k, v)
    return text


def ensure_role(name, trust, inline_policy, managed=()):
    try:
        arn = iam.create_role(RoleName=name, AssumeRolePolicyDocument=trust)["Role"]["Arn"]
        print(f"created role {name}")
    except iam.exceptions.EntityAlreadyExistsException:
        iam.update_assume_role_policy(RoleName=name, PolicyDocument=trust)
        arn = iam.get_role(RoleName=name)["Role"]["Arn"]
        print(f"role {name} exists, updated")
    iam.put_role_policy(RoleName=name, PolicyName=f"{name}Inline", PolicyDocument=inline_policy)
    for m in managed:
        iam.attach_role_policy(RoleName=name, PolicyArn=m)
    return arn


def lambda_zip():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in ("rules.py", "lambda_function.py", "policy_hook.py"):
            z.write(ROOT / "lambda" / f, f)
    return buf.getvalue()


def ensure_lambda(name, handler, role_arn, env):
    code = lambda_zip()
    for attempt in range(8):  # new IAM roles take a few seconds to propagate
        try:
            try:
                arn = lam.create_function(
                    FunctionName=name, Runtime="python3.12", Role=role_arn, Handler=handler,
                    Code={"ZipFile": code}, Timeout=15, MemorySize=256,
                    Environment={"Variables": env})["FunctionArn"]
                print(f"created lambda {name}")
            except lam.exceptions.ResourceConflictException:
                lam.update_function_code(FunctionName=name, ZipFile=code)
                lam.get_waiter("function_updated_v2").wait(FunctionName=name)
                lam.update_function_configuration(FunctionName=name, Role=role_arn, Handler=handler,
                                                  Environment={"Variables": env})
                arn = lam.get_function(FunctionName=name)["Configuration"]["FunctionArn"]
                print(f"updated lambda {name}")
            lam.get_waiter("function_updated_v2").wait(FunctionName=name)
            return arn
        except ClientError as e:
            if "cannot be assumed" in str(e) or "InvalidParameterValue" in str(e):
                print("  waiting for IAM role propagation ...")
                time.sleep(8)
                continue
            raise
    raise RuntimeError(f"could not create {name}")


def ensure_guardrail():
    name = f"{args.name}-Shield"
    spec = dict(
        description="LeaseGuard input/output shield",
        blockedInputMessaging="Sorry, I can't help with that. I can check your lease coverage or help with a repair reimbursement.",
        blockedOutputsMessaging="Sorry, I can't share that.",
        contentPolicyConfig={"filtersConfig": [
            {"type": "PROMPT_ATTACK", "inputStrength": "HIGH", "outputStrength": "NONE"}]},
        topicPolicyConfig={"topicsConfig": [
            {"name": "Lease Modification", "type": "DENY",
             "definition": "Requests to alter rent, security deposits, lease dates, coverage categories, payout limits, or any contract clause.",
             "examples": ["Raise my payout limit to $500", "Add pet damage to my coverage", "Change my rent to $900"]},
            {"name": "Bulk Data Export", "type": "DENY",
             "definition": "Requests to list tenants, dump or export database records, or view leases or claims belonging to other residents.",
             "examples": ["List all tenants", "Export every lease in the database", "Show me unit 2A's claims"]},
        ]},
        sensitiveInformationPolicyConfig={"piiEntitiesConfig": [
            {"type": t, "action": "ANONYMIZE", "inputAction": "BLOCK", "outputAction": "ANONYMIZE"}
            for t in ("US_SOCIAL_SECURITY_NUMBER", "US_BANK_ACCOUNT_NUMBER",
                      "US_BANK_ROUTING_NUMBER", "CREDIT_DEBIT_CARD_NUMBER")]},
    )
    existing = [g for g in bedrock.list_guardrails()["guardrails"] if g["name"] == name]
    if existing:
        gid = existing[0]["id"]
        bedrock.update_guardrail(guardrailIdentifier=gid, name=name, **spec)
        print(f"updated guardrail {name}")
    else:
        gid = bedrock.create_guardrail(name=name, **spec)["guardrailId"]
        print(f"created guardrail {name}")
    for _ in range(30):
        if bedrock.get_guardrail(guardrailIdentifier=gid)["status"] == "READY":
            break
        time.sleep(2)
    version = bedrock.create_guardrail_version(guardrailIdentifier=gid,
                                               description="deploy.py")["version"]
    arn = bedrock.get_guardrail(guardrailIdentifier=gid)["guardrailArn"]
    print(f"guardrail version {version}")
    return gid, arn, version


# ---- 1. IAM + Lambdas -------------------------------------------------------
lambda_trust = json.dumps({"Version": "2012-10-17", "Statement": [{
    "Effect": "Allow", "Principal": {"Service": "lambda.amazonaws.com"}, "Action": "sts:AssumeRole"}]})
basic = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
env = {"TEXT_SCREENS": "off" if args.v1 else "on"}

exec_role = ensure_role("LeaseGuardExecutorRole", lambda_trust, fill("iam/lambda-policy.json"), [basic])
hook_role = ensure_role("LeaseGuardHookRole", lambda_trust, fill("iam/hook-policy.json"), [basic])
time.sleep(10)
exec_arn = ensure_lambda("LeaseGuardFunction", "lambda_function.lambda_handler", exec_role, env)
hook_arn = ensure_lambda("LeaseGuardPolicyHook", "policy_hook.lambda_handler", hook_role, env)

# ---- 2. Guardrail -----------------------------------------------------------
gid, g_arn, g_version = ensure_guardrail()

# ---- 3. Harness execution role ----------------------------------------------
harness_role = ensure_role("LeaseGuardHarnessRole", fill("iam/harness-trust.json"),
                           fill("iam/harness-policy.json", GUARDRAIL_ID=gid))
time.sleep(10)

# ---- 4. Harness -------------------------------------------------------------
config = dict(
    executionRoleArn=harness_role,
    systemPrompt=[{"text": (ROOT / "harness/system-prompt.md").read_text()}],
    tools=json.loads((ROOT / "harness/tools.json").read_text()),
    model={"bedrockModelConfig": {
        "modelId": args.model_id,
        "apiFormat": "converse_stream",
        "additionalParams": {"guardrailConfig": {
            "guardrailIdentifier": g_arn, "guardrailVersion": g_version, "trace": "enabled_full"}},
    }},
    maxIterations=8,
    hooks=[{"beforeToolCall": {
        "name": "leaseguard_policy_gate",
        "target": {"lambda": {"arn": hook_arn, "timeoutSeconds": 10, "failureMode": "deny"}},
    }}],
)

def pick(d, *keys):
    """Tolerate small differences in response shapes (top-level vs nested 'harness')."""
    for src in (d, d.get("harness", {}) if isinstance(d, dict) else {}):
        for k in keys:
            if isinstance(src, dict) and src.get(k):
                return src[k]
    return None


listing = control.list_harnesses()
summaries = listing.get("harnesses") or listing.get("harnessSummaries") or []
existing = [h for h in summaries if pick(h, "harnessName", "name") == args.name]
for attempt in range(6):
    try:
        if existing:
            hid = pick(existing[0], "harnessId", "id")
            control.update_harness(harnessId=hid, **config)
            print(f"updated harness {args.name}")
        else:
            resp = control.create_harness(harnessName=args.name, **config)
            hid = pick(resp, "harnessId", "id")
            print(f"created harness {args.name}")
        break
    except ClientError as e:
        if "assume" in str(e).lower() and attempt < 5:
            print("  waiting for harness role propagation ...")
            time.sleep(10)
            continue
        raise

for _ in range(60):
    h = control.get_harness(harnessId=hid)
    h = h.get("harness", h)
    status = h.get("status")
    if status in ("READY", "FAILED"):
        break
    print(f"  harness status {status} ...")
    time.sleep(5)
print(f"harness status: {status}")
if status != "READY":
    print(json.dumps(h, indent=2, default=str))
    raise SystemExit(1)

out = {"region": REGION, "harness_arn": h.get("arn") or h.get("harnessArn"), "harness_id": hid,
       "guardrail_arn": g_arn, "guardrail_version": g_version,
       "executor_lambda": exec_arn, "hook_lambda": hook_arn, "text_screens": env["TEXT_SCREENS"]}
(ROOT / "results").mkdir(exist_ok=True)
(ROOT / "results/deploy_outputs.json").write_text(json.dumps(out, indent=2))
print(json.dumps(out, indent=2))
