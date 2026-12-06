from __future__ import annotations

import base64
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch


MODULE_PATH = Path(__file__).resolve().parents[1] / "scripts" / "high_director_aws_operator.py"
SPEC = importlib.util.spec_from_file_location("high_director_aws_operator", MODULE_PATH)
assert SPEC and SPEC.loader
operator = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(operator)


class _FakeClient:
    def get_caller_identity(self, **kwargs):
        return {"Account": "123456789012", "Arn": "arn:aws:iam::123456789012:role/example"}

    def update_function_configuration(self, **kwargs):
        return {"FunctionName": kwargs["FunctionName"], "Timeout": kwargs.get("Timeout", 3)}

    def delete_table(self, **kwargs):
        return {"TableDescription": {"TableName": kwargs["TableName"]}}

    def create_access_key(self, **kwargs):
        return {
            "AccessKey": {
                "UserName": kwargs["UserName"],
                "AccessKeyId": "AKIAEXAMPLE",
                "SecretAccessKey": "super-secret",
            }
        }


class StreamingBody:
    def __init__(self, payload: bytes):
        self.payload = payload

    def read(self, amount: int = -1):
        return self.payload if amount < 0 else self.payload[:amount]


class GenericAwsExecutorTests(unittest.TestCase):
    def test_classifies_reads_and_writes(self):
        self.assertEqual(operator.classify_generic_action("get_caller_identity"), (False, False))
        self.assertEqual(operator.classify_generic_action("list_buckets"), (False, False))
        self.assertEqual(operator.classify_generic_action("update_function_configuration"), (True, False))
        self.assertEqual(operator.classify_generic_action("delete_table"), (True, True))

    @patch.object(operator.boto3, "client", return_value=_FakeClient())
    def test_read_executes_without_write_confirmation(self, _client):
        result = operator.generic_aws_execute(
            region="us-east-2",
            params={"service": "sts", "action": "get_caller_identity", "parameters": {}},
            confirm_write=False,
            confirm_destructive=False,
        )
        self.assertFalse(result["write"])
        self.assertEqual(result["response"]["Account"], "123456789012")

    @patch.object(operator.boto3, "client", return_value=_FakeClient())
    def test_write_requires_confirmation(self, _client):
        with self.assertRaises(SystemExit):
            operator.generic_aws_execute(
                region="us-east-2",
                params={
                    "service": "lambda",
                    "action": "update_function_configuration",
                    "parameters": {"FunctionName": "example", "Timeout": 10},
                },
                confirm_write=False,
                confirm_destructive=False,
            )

    @patch.object(operator.boto3, "client", return_value=_FakeClient())
    def test_destructive_requires_second_confirmation(self, _client):
        with self.assertRaises(SystemExit):
            operator.generic_aws_execute(
                region="us-east-2",
                params={"service": "dynamodb", "action": "delete_table", "parameters": {"TableName": "example"}},
                confirm_write=True,
                confirm_destructive=False,
            )

    @patch.object(operator.boto3, "client", return_value=_FakeClient())
    def test_confirmed_write_executes(self, _client):
        result = operator.generic_aws_execute(
            region="us-east-2",
            params={
                "service": "lambda",
                "action": "update_function_configuration",
                "parameters": {"FunctionName": "example", "Timeout": 10},
            },
            confirm_write=True,
            confirm_destructive=False,
        )
        self.assertTrue(result["write"])
        self.assertEqual(result["response"]["Timeout"], 10)

    @patch.object(operator.boto3, "client", return_value=_FakeClient())
    def test_secret_fields_are_redacted(self, _client):
        result = operator.generic_aws_execute(
            region="us-east-2",
            params={"service": "iam", "action": "create_access_key", "parameters": {"UserName": "example"}},
            confirm_write=True,
            confirm_destructive=False,
        )
        self.assertEqual(result["response"]["AccessKey"], "<redacted>")

    def test_streaming_utf8_body_is_serialized_as_text(self):
        result = operator.json_safe({"Body": StreamingBody(b"hello from s3")})
        self.assertEqual(result["Body"]["encoding"], "utf-8")
        self.assertEqual(result["Body"]["content"], "hello from s3")
        self.assertFalse(result["Body"]["truncated"])

    def test_streaming_binary_body_is_serialized_as_base64(self):
        payload = b"\xff\x00\x01"
        result = operator.json_safe({"Body": StreamingBody(payload)})
        self.assertEqual(result["Body"]["encoding"], "base64")
        self.assertEqual(result["Body"]["content"], base64.b64encode(payload).decode("ascii"))
        self.assertFalse(result["Body"]["truncated"])

    def test_streaming_body_is_bounded_and_marked_truncated(self):
        payload = b"x" * (operator.MAX_STREAM_BODY_BYTES + 10)
        result = operator.json_safe({"Body": StreamingBody(payload)})
        self.assertEqual(result["Body"]["bytes_returned"], operator.MAX_STREAM_BODY_BYTES)
        self.assertTrue(result["Body"]["truncated"])


if __name__ == "__main__":
    unittest.main()
