#!/usr/bin/env python3
"""Structured AWS operator for High Director.

This script intentionally exposes a bounded operation catalog instead of arbitrary
shell execution. GitHub Actions obtains AWS credentials and assumes the existing
HighDirectorAwsAdmin role before invoking this script.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from typing import Any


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
}


def fail(message: str, code: int = 2) -> None:
    print(json.dumps({"ok": False, "error": message}, indent=2))
    raise SystemExit(code)


def run_aws(args: list[str], region: str | None = None) -> dict[str, Any] | list[Any]:
    cmd = ["aws", *args, "--output", "json", "--no-cli-pager"]
    if region:
        cmd.extend(["--region", region])

    proc = subprocess.run(cmd, text=True, capture_output=True, check=False)
    if proc.returncode != 0:
        stderr = proc.stderr.strip() or "AWS CLI command failed"
        fail(stderr, proc.returncode)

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
    """Return a bounded, non-secret inventory across representative AWS services."""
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

    if operation == "lambda_update_function_configuration":
        cmd = ["lambda", "update-function-configuration", "--function-name", str(require(params, "function_name"))]
        mutable = False
        if params.get("timeout") is not None:
            cmd.extend(["--timeout", str(int(params["timeout"]))])
            mutable = True
        if params.get("memory_size") is not None:
            cmd.extend(["--memory-size", str(int(params["memory_size"]))])
            mutable = True
        if params.get("description") is not None:
            cmd.extend(["--description", str(params["description"])])
            mutable = True
        if not mutable:
            fail("lambda_update_function_configuration requires timeout, memory_size, or description")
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

    if operation in WRITE_OPERATIONS and args.confirm_write.lower() != "true":
        fail("write operation requires confirm_write=true")

    if operation == "aws_inventory":
        result = compact_inventory(args.region)
    else:
        command = build_command(operation, params)
        result = run_aws(command, region=args.region)

    envelope = {
        "ok": True,
        "operation": operation,
        "region": args.region,
        "write": operation in WRITE_OPERATIONS,
        "result": result,
    }
    print(json.dumps(envelope, indent=2, sort_keys=True))
    write_summary(operation, envelope)
    write_result_file(envelope)
    return 0


if __name__ == "__main__":
    sys.exit(main())
