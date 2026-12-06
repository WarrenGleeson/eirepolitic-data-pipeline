#!/usr/bin/env python3
"""Structured AWS operator for High Director.

The operator preserves named read/write operations and exposes `aws_execute`, a
generic boto3-backed AWS API executor. GitHub Actions obtains AWS credentials and
assumes the existing HighDirectorAwsAdmin role before invoking this script.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import os
import subprocess
import sys
from decimal import Decimal
from typing import Any

import boto3
from botocore.exceptions import BotoCoreError, ClientError, ParamValidationError


READ_OPERATIONS = {
    "aws_inventory",
    "sts_get_caller_identity",
    "lambda_list_functions",
    "lambda_get_function",
    "lambda_get_function_configuration",
    "iam_get_role",
    "iam_list_role_policies",
    "iam_list_attached_role_policies",
    "cloudformation_describe_stacks",
    "logs_describe_log_groups",
    "logs_filter_log_events",
    "s3_list_buckets",
    "dynamodb_describe_table",
    "scheduler_get_schedule",
    "events_describe_rule",
}

WRITE_OPERATIONS = {
    "lambda_update_function_configuration",
    "aws_execute",
}

READ_PREFIXES = (
    "get_",
    "list_",
    "describe_",
    "head_",
    "lookup_",
    "search_",
    "query_",
    "scan",
    "batch_get_",
    "check_",
    "validate_",
    "simulate_",
)

DESTRUCTIVE_PREFIXES = (
    "delete_",
    "remove_",
    "terminate_",
    "destroy_",
    "deregister_",
    "deprovision_",
    "empty_",
)

SENSITIVE_KEY_PARTS = (
    "secret",
    "password",
    "token",
    "credential",
    "privatekey",
    "private_key",
    "accesskey",
    "access_key",
    "sessionkey",
    "session_key",
)

MAX_STREAM_BODY_BYTES = 1024 * 1024
STREAM_BODY_CLASS_NAMES = {"StreamingBody", "StreamingChecksumBody"}


def fail(message: str, code: int = 2) -> None:
    print(json.dumps({"ok": False, "error": message}, indent=2))
    raise SystemExit(code)


def serialize_streaming_body(value: Any) -> Any:
    if type(value).__name__ not in STREAM_BODY_CLASS_NAMES or not callable(getattr(value, "read", None)):
        return value
    data = value.read(MAX_STREAM_BODY_BYTES + 1)
    if not isinstance(data, (bytes, bytearray)):
        return {"streaming_body_error": "stream did not return bytes"}
    raw = bytes(data)
    truncated = len(raw) > MAX_STREAM_BODY_BYTES
    visible = raw[:MAX_STREAM_BODY_BYTES]
    try:
        text = visible.decode("utf-8")
    except UnicodeDecodeError:
        return {
            "encoding": "base64",
            "content": base64.b64encode(visible).decode("ascii"),
            "bytes_returned": len(visible),
            "truncated": truncated,
        }
    return {
        "encoding": "utf-8",
        "content": text,
        "bytes_returned": len(visible),
        "truncated": truncated,
    }


def json_safe(value: Any) -> Any:
    streaming = serialize_streaming_body(value)
    if streaming is not value:
        return streaming
    if isinstance(value, dict):
        return {str(k): json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [json_safe(v) for v in value]
    if isinstance(value, tuple):
        return [json_safe(v) for v in value]
    if isinstance(value, (dt.datetime, dt.date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, bytes):
        return {"redacted_binary_bytes": len(value)}
    return value


def is_sensitive_key(key: str) -> bool:
    normalized = key.lower().replace("-", "").replace(" ", "")
    return any(part.replace("_", "") in normalized for part in SENSITIVE_KEY_PARTS)


def redact_sensitive(value: Any) -> Any:
    if isinstance(value, dict):
        redacted: dict[str, Any] = {}
        for key, item in value.items():
            key_text = str(key)
            if is_sensitive_key(key_text):
                redacted[key_text] = "<redacted>"
            else:
                redacted[key_text] = redact_sensitive(item)
        return redacted
    if isinstance(value, list):
        return [redact_sensitive(v) for v in value]
    if isinstance(value, tuple):
        return [redact_sensitive(v) for v in value]
    if isinstance(value, str):
        lowered = value.lower()
        if "x-amz-signature=" in lowered or "x-amz-security-token=" in lowered:
            return "<redacted-signed-url>"
        return value
    return json_safe(value)


def run_aws(args: list[str], region: str | None = None) -> dict[str, Any] | list[Any]:
    cmd = ["aws", *args, "--output", "json", "--no-cli-pager"]
    if region:
        cmd.extend(["--region", region])
    proc = subprocess.run(cmd, text=True, capture_output=True, check=False)
    if proc.returncode != 0:
        fail(proc.stderr.strip() or "AWS CLI command failed", proc.returncode)
    text = proc.stdout.strip()
    if not text:
        return {"ok": True}
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {"output": text}


def run_aws_soft(args: list[str], region: str | None = None) -> dict[str, Any]:
    cmd = ["aws", *args, "--output", "json", "--no-cli-pager"]
    if region:
        cmd.extend(["--region", region])
    proc = subprocess.run(cmd, text=True, capture_output=True, check=False)
    if proc.returncode != 0:
        return {"ok": False, "error": (proc.stderr.strip() or "AWS CLI command failed")[:2000]}
    text = proc.stdout.strip()
    if not text:
        return {"ok": True, "result": {}}
    try:
        return {"ok": True, "result": json.loads(text)}
    except json.JSONDecodeError:
        return {"ok": True, "result": {"output": text[:10000]}}


def require(params: dict[str, Any], name: str) -> Any:
    value = params.get(name)
    if value is None or value == "":
        fail(f"missing required parameter: {name}")
    return value


def compact_inventory(region: str) -> dict[str, Any]:
    identity = run_aws_soft(["sts", "get-caller-identity"], region)
    functions = run_aws_soft(["lambda", "list-functions", "--max-items", "50"], region)
    log_groups = run_aws_soft(["logs", "describe-log-groups", "--limit", "50"], region)
    buckets = run_aws_soft(["s3api", "list-buckets"])
    tables = run_aws_soft(["dynamodb", "list-tables", "--limit", "50"], region)
    schedules = run_aws_soft(["scheduler", "list-schedules", "--max-results", "50"], region)
    rules = run_aws_soft(["events", "list-rules", "--limit", "50"], region)
    stacks = run_aws_soft([
        "cloudformation", "list-stacks", "--stack-status-filter",
        "CREATE_COMPLETE", "UPDATE_COMPLETE", "UPDATE_ROLLBACK_COMPLETE",
    ], region)

    def lambda_summary(payload: dict[str, Any]) -> Any:
        if not payload.get("ok"):
            return payload
        items = payload.get("result", {}).get("Functions", [])
        return {
            "ok": True,
            "count": len(items),
            "items": [
                {
                    "FunctionName": item.get("FunctionName"),
                    "Runtime": item.get("Runtime"),
                    "MemorySize": item.get("MemorySize"),
                    "Timeout": item.get("Timeout"),
                    "LastModified": item.get("LastModified"),
                }
                for item in items[:50]
            ],
        }

    def names(payload: dict[str, Any], key: str, field: str | None = None) -> Any:
        if not payload.get("ok"):
            return payload
        value = payload.get("result", {}).get(key, [])
        if field:
            value = [item.get(field) for item in value if isinstance(item, dict)]
        return {"ok": True, "count": len(value), "items": value[:50]}

    return {
        "identity": identity,
        "lambda": lambda_summary(functions),
        "log_groups": names(log_groups, "logGroups", "logGroupName"),
        "s3_buckets": names(buckets, "Buckets", "Name"),
        "dynamodb_tables": names(tables, "TableNames"),
        "scheduler_schedules": names(schedules, "Schedules", "Name"),
        "eventbridge_rules": names(rules, "Rules", "Name"),
        "cloudformation_stacks": names(stacks, "StackSummaries", "StackName"),
    }


def classify_generic_action(action: str) -> tuple[bool, bool]:
    normalized = action.strip().lower()
    is_read = normalized == "scan" or normalized.startswith(READ_PREFIXES)
    is_destructive = normalized.startswith(DESTRUCTIVE_PREFIXES)
    return (not is_read, is_destructive)


def generic_aws_execute(*, region: str, params: dict[str, Any], confirm_write: bool, confirm_destructive: bool) -> dict[str, Any]:
    service = require(params, "service")
    action = require(params, "action")
    call_parameters = params.get("parameters", {})
    if not isinstance(service, str) or not service.strip():
        fail("aws_execute service must be a non-empty string")
    if not isinstance(action, str) or not action.strip():
        fail("aws_execute action must be a non-empty string")
    if not isinstance(call_parameters, dict):
        fail("aws_execute parameters must be an object")
    service = service.strip()
    action = action.strip()
    is_write, is_destructive = classify_generic_action(action)
    if is_write and not confirm_write:
        fail("aws_execute write operation requires confirm_write=true")
    if is_destructive and not confirm_destructive:
        fail("aws_execute destructive operation requires confirm_destructive=true")
    try:
        client = boto3.client(service, region_name=region)
        method = getattr(client, action, None)
        if method is None or not callable(method) or action.startswith("_"):
            fail(f"unsupported boto3 action for {service}: {action}")
        response = method(**call_parameters)
    except SystemExit:
        raise
    except (ClientError, BotoCoreError, ParamValidationError) as exc:
        fail(f"AWS {service}.{action} failed: {exc}")
    except TypeError as exc:
        fail(f"AWS {service}.{action} parameter error: {exc}")
    except Exception as exc:
        fail(f"unable to execute AWS {service}.{action}: {type(exc).__name__}")
    return {
        "service": service,
        "action": action,
        "write": is_write,
        "destructive": is_destructive,
        "response": redact_sensitive(json_safe(response)),
    }


def typed_lambda_update(*, region: str, params: dict[str, Any]) -> dict[str, Any]:
    """Revision-guarded typed Lambda configuration update.

    `environment` is a complete replacement map, matching Lambda's API semantics.
    When environment is supplied, revision_id is mandatory to reduce accidental
    overwrites of concurrent production changes.
    """
    function_name = str(require(params, "function_name"))
    request: dict[str, Any] = {"FunctionName": function_name}

    if params.get("description") is not None:
        request["Description"] = str(params["description"])
    if params.get("memory_size") is not None:
        request["MemorySize"] = int(params["memory_size"])
    if params.get("timeout") is not None:
        request["Timeout"] = int(params["timeout"])
    if params.get("revision_id"):
        request["RevisionId"] = str(params["revision_id"])

    if "environment" in params:
        environment = params["environment"]
        if not isinstance(environment, dict):
            fail("lambda environment must be a complete object of string key/value pairs")
        if not params.get("revision_id"):
            fail("lambda environment replacement requires revision_id")
        variables: dict[str, str] = {}
        for key, value in environment.items():
            if not isinstance(key, str) or not isinstance(value, str):
                fail("lambda environment keys and values must all be strings")
            variables[key] = value
        request["Environment"] = {"Variables": variables}

    mutable_fields = {"Description", "MemorySize", "Timeout", "Environment"}
    if not mutable_fields.intersection(request):
        fail("lambda_update_function_configuration requires description, memory_size, timeout, or environment")

    try:
        client = boto3.client("lambda", region_name=region)
        response = client.update_function_configuration(**request)
    except (ClientError, BotoCoreError, ParamValidationError) as exc:
        fail(f"AWS lambda.update_function_configuration failed: {exc}")
    except TypeError as exc:
        fail(f"AWS lambda.update_function_configuration parameter error: {exc}")

    return redact_sensitive(json_safe(response))


def build_command(operation: str, params: dict[str, Any]) -> list[str]:
    if operation == "sts_get_caller_identity":
        return ["sts", "get-caller-identity"]
    if operation == "lambda_list_functions":
        return ["lambda", "list-functions"]
    if operation == "lambda_get_function":
        return ["lambda", "get-function", "--function-name", str(require(params, "function_name"))]
    if operation == "lambda_get_function_configuration":
        return ["lambda", "get-function-configuration", "--function-name", str(require(params, "function_name"))]
    if operation == "iam_get_role":
        return ["iam", "get-role", "--role-name", str(require(params, "role_name"))]
    if operation == "iam_list_role_policies":
        return ["iam", "list-role-policies", "--role-name", str(require(params, "role_name"))]
    if operation == "iam_list_attached_role_policies":
        return ["iam", "list-attached-role-policies", "--role-name", str(require(params, "role_name"))]
    if operation == "cloudformation_describe_stacks":
        cmd = ["cloudformation", "describe-stacks"]
        if params.get("stack_name"):
            cmd.extend(["--stack-name", str(params["stack_name"])])
        return cmd
    if operation == "logs_describe_log_groups":
        cmd = ["logs", "describe-log-groups"]
        if params.get("log_group_name_prefix"):
            cmd.extend(["--log-group-name-prefix", str(params["log_group_name_prefix"])])
        return cmd
    if operation == "logs_filter_log_events":
        cmd = ["logs", "filter-log-events", "--log-group-name", str(require(params, "log_group_name"))]
        if params.get("filter_pattern"):
            cmd.extend(["--filter-pattern", str(params["filter_pattern"])])
        if params.get("start_time") is not None:
            cmd.extend(["--start-time", str(int(params["start_time"]))])
        if params.get("end_time") is not None:
            cmd.extend(["--end-time", str(int(params["end_time"]))])
        cmd.extend(["--limit", str(int(params.get("limit", 100)))])
        return cmd
    if operation == "s3_list_buckets":
        return ["s3api", "list-buckets"]
    if operation == "dynamodb_describe_table":
        return ["dynamodb", "describe-table", "--table-name", str(require(params, "table_name"))]
    if operation == "scheduler_get_schedule":
        cmd = ["scheduler", "get-schedule", "--name", str(require(params, "name"))]
        if params.get("group_name"):
            cmd.extend(["--group-name", str(params["group_name"])])
        return cmd
    if operation == "events_describe_rule":
        cmd = ["events", "describe-rule", "--name", str(require(params, "name"))]
        if params.get("event_bus_name"):
            cmd.extend(["--event-bus-name", str(params["event_bus_name"])])
        return cmd
    fail(f"unsupported operation: {operation}")
    raise AssertionError("unreachable")


def write_summary(operation: str, result: Any) -> None:
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary_path:
        return
    with open(summary_path, "a", encoding="utf-8") as handle:
        handle.write(f"## High Director AWS operator: `{operation}`\n\n")
        handle.write("```json\n")
        encoded = json.dumps(result, indent=2, sort_keys=True)
        handle.write(encoded[:60000])
        if len(encoded) > 60000:
            handle.write("\n... output truncated in step summary ...")
        handle.write("\n```\n")


def write_result_file(envelope: dict[str, Any]) -> None:
    path = os.environ.get("HD_RESULT_PATH", "high-director-aws-result.json")
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(envelope, handle, indent=2, sort_keys=True)
        handle.write("\n")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--operation", required=True)
    parser.add_argument("--region", default="us-east-2")
    parser.add_argument("--parameters-json", default="{}")
    parser.add_argument("--confirm-write", default="false")
    parser.add_argument("--confirm-destructive", default="false")
    args = parser.parse_args()
    try:
        params = json.loads(args.parameters_json or "{}")
    except json.JSONDecodeError as exc:
        fail(f"parameters_json is not valid JSON: {exc}")
    if not isinstance(params, dict):
        fail("parameters_json must decode to an object")

    operation = args.operation
    if operation not in READ_OPERATIONS | WRITE_OPERATIONS:
        fail(f"operation not allowlisted: {operation}")
    confirm_write = args.confirm_write.lower() == "true"
    confirm_destructive = args.confirm_destructive.lower() == "true"

    if operation == "lambda_update_function_configuration" and not confirm_write:
        fail("write operation requires confirm_write=true")

    if operation == "aws_inventory":
        result = compact_inventory(args.region)
        write = False
        destructive = False
    elif operation == "aws_execute":
        result = generic_aws_execute(
            region=args.region,
            params=params,
            confirm_write=confirm_write,
            confirm_destructive=confirm_destructive,
        )
        write = bool(result.get("write"))
        destructive = bool(result.get("destructive"))
    elif operation == "lambda_update_function_configuration":
        result = typed_lambda_update(region=args.region, params=params)
        write = True
        destructive = False
    else:
        result = redact_sensitive(run_aws(build_command(operation, params), region=args.region))
        write = False
        destructive = False

    envelope = {
        "ok": True,
        "operation": operation,
        "region": args.region,
        "write": write,
        "destructive": destructive,
        "result": result,
    }
    print(json.dumps(envelope, indent=2, sort_keys=True))
    write_summary(operation, envelope)
    write_result_file(envelope)
    return 0


if __name__ == "__main__":
    sys.exit(main())
