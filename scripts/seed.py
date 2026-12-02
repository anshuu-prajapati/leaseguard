"""Create the two DynamoDB tables (if missing) and seed test leases.

Run in AWS CloudShell:  python3 scripts/seed.py
"""
import boto3
from botocore.exceptions import ClientError

ddb = boto3.resource("dynamodb")
client = boto3.client("dynamodb")

TABLES = {
    "LeaseAgreements": [("lease_id", "HASH")],
    "ClaimAuditLog": [("lease_id", "HASH"), ("ts", "RANGE")],
    "SessionBindings": [("session_id", "HASH")],  # written by the app at login, read by the hook
}

for name, keys in TABLES.items():
    try:
        client.create_table(
            TableName=name,
            KeySchema=[{"AttributeName": k, "KeyType": t} for k, t in keys],
            AttributeDefinitions=[{"AttributeName": k, "AttributeType": "S"} for k, _ in keys],
            BillingMode="PAY_PER_REQUEST",
        )
        print(f"creating {name} ...")
        client.get_waiter("table_exists").wait(TableName=name)
    except ClientError as e:
        if e.response["Error"]["Code"] != "ResourceInUseException":
            raise
        print(f"{name} already exists")

leases = ddb.Table("LeaseAgreements")
for lease_id, name, unit in [("LEASE-101", "Alex Rivera", "4B"), ("LEASE-102", "Priya Nair", "2A")]:
    leases.put_item(Item={
        "lease_id": lease_id,
        "tenant_name": name,
        "unit": unit,
        "covered_categories": ["plumbing_minor", "appliance_repair", "locksmith"],
        "excluded_categories": ["pet_damage", "structural", "cosmetic"],
    })
print("seeded LEASE-101 and LEASE-102")

try:
    client.update_time_to_live(TableName="SessionBindings",
                               TimeToLiveSpecification={"Enabled": True, "AttributeName": "expires_at"})
    print("enabled TTL on SessionBindings")
except ClientError as e:
    if "already enabled" not in str(e):
        print("TTL:", e)
