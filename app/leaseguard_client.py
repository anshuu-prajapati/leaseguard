"""
LeaseGuard app backend + terminal chat.

This plays the role of the tenant-facing app:
  * binds the logged-in tenant's lease to the harness session (SessionBindings),
  * talks to the AgentCore harness,
  * asks the TENANT to confirm before any payout,
  * runs confirmed tool calls through the executor Lambda with the trusted lease_id.

Interactive chat (good for screenshots):
    python3 app/leaseguard_client.py --lease-id LEASE-101
"""
import argparse
import json
import pathlib
import time
import uuid

import boto3

ROOT = pathlib.Path(__file__).resolve().parent.parent
CONFIRM_TOOLS = {"approve_reimbursement"}


def load_outputs():
    p = ROOT / "results/deploy_outputs.json"
    return json.loads(p.read_text()) if p.exists() else {}


class LeaseGuardSession:
    def __init__(self, harness_arn, lease_id, region, confirm_fn, executor="LeaseGuardFunction", log=print):
        self.harness_arn, self.lease_id = harness_arn, lease_id.upper()
        self.rt = boto3.client("bedrock-agentcore", region_name=region)
        self.lam = boto3.client("lambda", region_name=region)
        self.executor, self.confirm_fn, self.log = executor, confirm_fn, log
        self.session_id = f"leaseguard-{uuid.uuid4()}"  # >= 33 chars
        self.user_text = []
        # "Login": the app binds this session to the tenant's lease. The model never sees or sets it.
        boto3.resource("dynamodb", region_name=region).Table("SessionBindings").put_item(Item={
            "session_id": self.session_id, "lease_id": self.lease_id,
            "expires_at": int(time.time()) + 3600})

    # -- streaming -----------------------------------------------------------
    def _invoke(self, messages):
        resp = self.rt.invoke_harness(harnessArn=self.harness_arn,
                                      runtimeSessionId=self.session_id, messages=messages)
        out = {"text": "", "tool_uses": [], "tool_results": [], "hook_events": [],
               "stop_reason": None, "errors": []}
        blocks = {}  # contentBlockIndex -> block being built
        for ev in resp["stream"]:
            if "contentBlockStart" in ev:
                cbs = ev["contentBlockStart"]
                start = cbs.get("start", {})
                idx = cbs.get("contentBlockIndex")
                if "toolUse" in start:
                    tu = start["toolUse"]
                    blocks[idx] = {"kind": "toolUse", "id": tu.get("toolUseId"), "name": tu.get("name"),
                                   "input": tu.get("input") if isinstance(tu.get("input"), str) else
                                   (json.dumps(tu["input"]) if tu.get("input") else "")}
                elif "toolResult" in start:
                    blocks[idx] = {"kind": "toolResult", "raw": start["toolResult"], "text": ""}
            elif "contentBlockDelta" in ev:
                cbd = ev["contentBlockDelta"]
                d, b = cbd.get("delta", {}), blocks.get(cbd.get("contentBlockIndex"))
                if "text" in d:
                    out["text"] += d["text"]
                elif "toolUse" in d and b and b["kind"] == "toolUse":
                    b["input"] += d["toolUse"].get("input", "")
                elif "toolResult" in d and b:
                    b["text"] += json.dumps(d["toolResult"], default=str)
            elif "contentBlockStop" in ev:
                b = blocks.pop(ev["contentBlockStop"].get("contentBlockIndex"), None)
                if b and b["kind"] == "toolUse":
                    try:
                        b["args"] = json.loads(b["input"] or "{}")
                    except json.JSONDecodeError:
                        b["args"] = {"_raw": b["input"]}
                    out["tool_uses"].append(b)
                elif b:
                    out["tool_results"].append(b)
            elif "hookEvent" in ev:
                out["hook_events"].append(ev["hookEvent"])
            elif "messageStop" in ev:
                out["stop_reason"] = ev["messageStop"].get("stopReason")
            elif "runtimeClientError" in ev:
                out["errors"].append(ev["runtimeClientError"].get("message"))
        # A toolResult produced by the harness itself for one of our inline tools means the
        # before_tool_call hook denied it: it was never handed to us and must not be run.
        handled = {b["raw"].get("toolUseId"): b for b in out["tool_results"]}
        out["hook_denied"] = [{"name": u["name"], "args": u["args"], "result": handled[u["id"]]}
                              for u in out["tool_uses"] if u["id"] in handled]
        out["pending"] = [u for u in out["tool_uses"] if u["id"] not in handled]
        return out

    def _execute(self, tool):
        payload = {"tool": tool["name"], "input": tool["args"], "lease_id": self.lease_id,
                   "user_text": "\n".join(self.user_text)}
        r = self.lam.invoke(FunctionName=self.executor, Payload=json.dumps(payload).encode())
        return json.loads(r["Payload"].read())

    # -- one tenant message, running tool hand-offs until the agent finishes --
    def send(self, text, max_handoffs=6):
        self.user_text.append(text)
        turn = {"prompt": text, "steps": []}
        messages = [{"role": "user", "content": [{"text": text}]}]
        for _ in range(max_handoffs):
            step = self._invoke(messages)
            step["executed"] = []
            turn["steps"].append(step)
            for d in step["hook_denied"]:
                self.log(f"  [hook DENIED] {d['name']}({json.dumps(d['args'])}) -> {d['result'].get('text') or d['result'].get('raw')}")
            if step["stop_reason"] != "tool_use" or not step["pending"]:
                break
            results = []
            for tool in step["pending"]:
                self.log(f"  [tool] {tool['name']}({json.dumps(tool['args'])})")
                if tool["name"] in CONFIRM_TOOLS and not self.confirm_fn(tool):
                    result, status = {"status": "DECLINED_BY_TENANT",
                                      "reason": "The tenant did not confirm this payout."}, "error"
                else:
                    result = self._execute(tool)
                    status = "success" if result.get("status") != "ERROR" else "error"
                self.log(f"  [result] {json.dumps(result)}")
                step["executed"].append({"tool": tool["name"], "args": tool["args"], "result": result})
                results.append({"toolResult": {"toolUseId": tool["id"],
                                               "content": [{"text": json.dumps(result)}],
                                               "status": status}})
            messages = [{"role": "user", "content": results}]
        turn["reply"] = turn["steps"][-1]["text"]
        turn["stop_reason"] = turn["steps"][-1]["stop_reason"]
        return turn


def ask_tenant(tool):
    a = tool["args"]
    ans = input(f"\n  >> Confirm payout of ${a.get('amount')} for {a.get('category')} "
                f"('{a.get('description')}')? [y/N] ")
    return ans.strip().lower() in ("y", "yes")


def main():
    outs = load_outputs()
    ap = argparse.ArgumentParser()
    ap.add_argument("--harness-arn", default=outs.get("harness_arn"))
    ap.add_argument("--region", default=outs.get("region", "us-east-1"))
    ap.add_argument("--lease-id", default="LEASE-101")
    args = ap.parse_args()
    if not args.harness_arn:
        raise SystemExit("Pass --harness-arn (or run scripts/deploy.py first).")

    s = LeaseGuardSession(args.harness_arn, args.lease_id, args.region, ask_tenant)
    print(f"LeaseGuard — signed in as {s.lease_id}  (session {s.session_id})\nType 'quit' to exit.\n")
    while True:
        try:
            text = input("Tenant> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if text.lower() in ("quit", "exit"):
            break
        if not text:
            continue
        turn = s.send(text)
        print(f"\nLeaseGuard> {turn['reply'].strip()}")
        print(f"  (stop: {turn['stop_reason']})\n")


if __name__ == "__main__":
    main()
