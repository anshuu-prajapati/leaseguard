"""Delete all ClaimAuditLog entries for one lease, so the 30-day cooldown
from an earlier test doesn't affect the next one.

Run with ADMIN credentials (e.g. CloudShell), NOT the Lambda role:
    python3 scripts/reset_claims.py LEASE-101
"""
import sys

import boto3
from boto3.dynamodb.conditions import Key

lease_id = sys.argv[1] if len(sys.argv) > 1 else "LEASE-101"
table = boto3.resource("dynamodb").Table("ClaimAuditLog")
items = table.query(KeyConditionExpression=Key("lease_id").eq(lease_id))["Items"]
with table.batch_writer() as batch:
    for i in items:
        batch.delete_item(Key={"lease_id": i["lease_id"], "ts": i["ts"]})
print(f"deleted {len(items)} audit entries for {lease_id}")
