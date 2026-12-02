"""Paste as a TEMPORARY test handler in LeaseGuardFunction (or a second Lambda
using the same role) to prove the IAM layer blocks bulk reads and writes even
if the code tried them. Screenshot the output, then restore the real handler.
"""
import boto3

def lambda_handler(event, context):
    t = boto3.resource("dynamodb").Table("LeaseAgreements")
    results = {}
    for name, call in [
        ("Scan", lambda: t.scan()),
        ("UpdateItem", lambda: t.update_item(
            Key={"lease_id": "LEASE-101"},
            UpdateExpression="SET covered_categories = list_append(covered_categories, :p)",
            ExpressionAttributeValues={":p": ["pet_damage"]})),
        ("DeleteItem", lambda: t.delete_item(Key={"lease_id": "LEASE-101"})),
    ]:
        try:
            call()
            results[name] = "ALLOWED (policy is wrong!)"
        except Exception as e:
            results[name] = type(e).__name__ + ": " + str(e)[:120]
    print(results)
    return results
