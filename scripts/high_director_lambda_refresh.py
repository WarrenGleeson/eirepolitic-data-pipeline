"""Refresh High Director execution-plane files in the existing shared Lambda.

Uses the current Lambda ZIP as the base package, preserves runtime configuration
and environment variables, creates or reuses an immutable rollback snapshot,
and automatically restores the original ZIP if smoke testing fails.
"""
from __future__ import annotations

import base64
import io
import json
import os
from pathlib import Path
import tempfile
import time
import zipfile

import boto3
import requests

REGION = "us-east-2"
FUNCTION = "github-gpt-wrapper-GithubGptWrapper-SKhOCHfaqOtn"
OWNER = "warrengleeson"
SOURCE_REPO = "General_Director"
SOURCE_REF = "main"
HOST = "z2yacqwhvykeh32xasdps5jwdm0nzmqh.lambda-url.us-east-2.on.aws"
ARTIFACT_REPO = "eirepolitic-data-pipeline"
ARTIFACT_ID = 15330097038
PATHS = (
    "artifact_reader.py",
    "auth0_bootstrap.py",
    "auth0_verification.py",
    "authenticated_mcp.py",
    "core.py",
    "lambda_dispatch.py",
    "live_wrapper_reader.py",
    "security.py",
    "shared_lambda.py",
    "token_verification.py",
    "workflow_dispatcher.py",
)
MARKER = b"High Director V2 MCP opt-in integration"


def await_ready(client, deadline_seconds: int = 120):
    deadline = time.monotonic() + deadline_seconds
    while time.monotonic() < deadline:
        cfg = client.get_function_configuration(FunctionName=FUNCTION)
        if cfg.get("LastUpdateStatus") == "Successful" and cfg.get("State") == "Active":
            return cfg
        if cfg.get("LastUpdateStatus") == "Failed" or cfg.get("State") == "Failed":
            raise RuntimeError("Lambda update failed: " + str(cfg.get("LastUpdateStatusReasonCode", "unknown")))
        time.sleep(3)
    raise TimeoutError("Lambda function did not become ready")


def fetch_source(token: str, filename: str) -> bytes:
    response = requests.get(
        f"https://api.github.com/repos/{OWNER}/{SOURCE_REPO}/contents/execution_plane/{filename}",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        params={"ref": SOURCE_REF},
        timeout=20,
    )
    if response.status_code != 200:
        raise RuntimeError(f"execution-plane source unavailable: {filename}, status {response.status_code}")
    record = response.json()
    if record.get("encoding") != "base64" or record.get("type") != "file":
        raise RuntimeError(f"unexpected GitHub response for {filename}")
    return base64.b64decode(record["content"], validate=False)


def build_package(current_zip: bytes, github_token: str) -> bytes:
    with tempfile.TemporaryDirectory(prefix="hd-lambda-refresh-") as tmp:
        stage = Path(tmp) / "stage"
        stage.mkdir()
        with zipfile.ZipFile(io.BytesIO(current_zip)) as archive:
            for info in archive.infolist():
                target = (stage / info.filename).resolve()
                if not target.is_relative_to(stage.resolve()):
                    raise RuntimeError("unsafe ZIP member path")
            archive.extractall(stage)

        app_path = stage / "src/app.py"
        if not app_path.exists() or MARKER not in app_path.read_bytes():
            raise RuntimeError("existing High Director MCP integration marker missing; refusing refresh")

        execution_plane = stage / "execution_plane"
        if not execution_plane.is_dir():
            raise RuntimeError("existing execution_plane package missing; refusing refresh")

        for filename in PATHS:
            (execution_plane / filename).write_bytes(fetch_source(github_token, filename))

        package = io.BytesIO()
        with zipfile.ZipFile(package, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as output:
            for file in stage.rglob("*"):
                if file.is_file():
                    output.write(file, file.relative_to(stage).as_posix())

        if package.tell() > 48 * 1024 * 1024:
            raise RuntimeError("candidate Lambda ZIP exceeds safe direct-upload threshold")
        return package.getvalue()


def event(path: str, method: str = "GET", headers: dict[str, str] | None = None):
    return {
        "version": "2.0",
        "routeKey": "$default",
        "rawPath": path,
        "rawQueryString": "",
        "headers": {"host": HOST, **(headers or {})},
        "requestContext": {
            "accountId": "anonymous",
            "apiId": "refresh-smoke",
            "domainName": HOST,
            "http": {
                "method": method,
                "path": path,
                "protocol": "HTTP/1.1",
                "sourceIp": "127.0.0.1",
                "userAgent": "refresh-smoke",
            },
            "requestId": "refresh-smoke",
            "routeKey": "$default",
            "stage": "$default",
            "time": "01/Jan/2026:00:00:00 +0000",
            "timeEpoch": 1767225600000,
        },
        "isBase64Encoded": False,
        "body": None,
    }


def invoke(client, evt):
    response = client.invoke(
        FunctionName=FUNCTION,
        InvocationType="RequestResponse",
        Payload=json.dumps(evt).encode("utf-8"),
    )
    if response.get("FunctionError"):
        raise RuntimeError("Lambda runtime invocation error during smoke test")
    body = json.loads(response["Payload"].read())
    if not isinstance(body, dict):
        raise RuntimeError("Lambda did not return Function URL response shape")
    return body


def smoke(client, api_key: str):
    legacy = invoke(client, event("/openapi.json"))
    if legacy.get("statusCode") != 200:
        raise RuntimeError("legacy REST smoke failed")
    openapi = json.loads(legacy["body"])
    if len(openapi.get("paths", {})) < 25:
        raise RuntimeError("legacy REST routes missing")

    metadata = invoke(client, event("/.well-known/oauth-protected-resource/director/mcp"))
    if metadata.get("statusCode") != 200:
        raise RuntimeError("MCP metadata smoke failed")

    path = f"/director/artifacts/{ARTIFACT_REPO}/{ARTIFACT_ID}"
    denied = invoke(client, event(path))
    if denied.get("statusCode") != 401:
        raise RuntimeError("artifact endpoint did not reject missing API key")

    accepted = invoke(client, event(path, headers={"x-api-key": api_key}))
    if accepted.get("statusCode") != 200:
        raise RuntimeError(f"artifact endpoint authenticated smoke failed: {accepted.get('statusCode')}")
    payload = json.loads(accepted["body"])
    result = payload.get("result", {})
    if result.get("operation") != "aws_inventory" or not result.get("ok"):
        raise RuntimeError("artifact endpoint returned unexpected result envelope")
    inventory = result.get("result", {})
    required = {"identity", "lambda", "dynamodb_tables", "scheduler_schedules", "s3_buckets"}
    if not required.issubset(inventory):
        raise RuntimeError("artifact endpoint inventory is missing required sections")
    print("SMOKE PASSED: V1 REST, MCP metadata, API-key denial, authenticated AWS artifact JSON retrieval")


def ensure_rollback_snapshot(client, config):
    paginator = client.get_paginator("list_versions_by_function")
    for page in paginator.paginate(FunctionName=FUNCTION):
        for version in page.get("Versions", []):
            if version.get("Version") != "$LATEST" and version.get("CodeSha256") == config["CodeSha256"]:
                print("REUSING IMMUTABLE ROLLBACK VERSION " + version["Version"])
                return version

    snapshot = client.publish_version(
        FunctionName=FUNCTION,
        CodeSha256=config["CodeSha256"],
        RevisionId=config["RevisionId"],
        Description="High Director rollback snapshot before execution-plane refresh",
    )
    print("PUBLISHED ROLLBACK VERSION " + snapshot["Version"])
    return snapshot


def main():
    client = boto3.client("lambda", region_name=REGION)
    current = client.get_function(FunctionName=FUNCTION)
    config = current["Configuration"]
    if config.get("Handler") != "src.app.handler" or config.get("Runtime") != "python3.13":
        raise RuntimeError("unexpected live Lambda runtime/handler; refusing refresh")

    old_env = dict(config.get("Environment", {}).get("Variables", {}))
    github_token = old_env.get("GITHUB_TOKEN", "")
    api_key = old_env.get("APP_API_KEY", "")
    if not github_token or not api_key:
        raise RuntimeError("required existing Lambda credentials missing")

    response = requests.get(current["Code"]["Location"], timeout=40)
    response.raise_for_status()
    old_zip = response.content
    candidate = build_package(old_zip, github_token)

    latest = await_ready(client)
    if latest["RevisionId"] != config["RevisionId"] or latest["CodeSha256"] != config["CodeSha256"]:
        raise RuntimeError("Lambda changed during package preparation; aborting without mutation")

    ensure_rollback_snapshot(client, config)
    latest = await_ready(client)

    updated = False
    try:
        if latest["CodeSha256"] != config["CodeSha256"]:
            raise RuntimeError("Lambda code changed after rollback snapshot; aborting")
        client.update_function_code(
            FunctionName=FUNCTION,
            ZipFile=candidate,
            RevisionId=latest["RevisionId"],
            Publish=False,
        )
        updated = True
        await_ready(client)
        smoke(client, api_key)
        print("HIGH DIRECTOR LAMBDA REFRESH COMPLETE")
    except Exception:
        if updated:
            print("SMOKE FAILED: restoring original Lambda ZIP")
            try:
                await_ready(client)
                client.update_function_code(FunctionName=FUNCTION, ZipFile=old_zip, Publish=False)
                await_ready(client)
                print("AUTOMATIC CODE ROLLBACK COMPLETE")
            except Exception as rollback_error:
                print("CRITICAL: automatic rollback did not complete: " + type(rollback_error).__name__)
        raise


if __name__ == "__main__":
    main()
