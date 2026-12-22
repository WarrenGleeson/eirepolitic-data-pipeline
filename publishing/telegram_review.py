"""Owner-only Telegram review pilot. Deliberately has no publishing powers."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

PROJECT = "party_issue_monthly_profile_v2"
SOURCE_BUCKET = "eirepolitic-data"
REVIEW_PREFIX = f"processed/instagram/{PROJECT}/"
LINK_TTL = 900
_ID = re.compile(r"[1-9][0-9]{0,19}-[1-9][0-9]{0,5}")
_SAFE = re.compile(r"[A-Za-z0-9_.-]{1,160}")
_TOKEN = re.compile(r"[0-9]+:[A-Za-z0-9_-]{20,}")
_SECRET = re.compile(r"[A-Za-z0-9_-]{32,256}")


class TelegramRejected(RuntimeError):
    """Telegram returned an explicit failure (safe to fall back from a photo)."""


class TelegramUncertain(RuntimeError):
    """Delivery outcome is unknown. Never automatically resend."""


@dataclass(frozen=True)
class Config:
    token: str
    webhook_secret: str
    owner_id: int

    @classmethod
    def load(cls, data: dict) -> "Config":
        token, secret, owner = (data.get(k) for k in ("bot_token", "webhook_secret", "owner_user_id"))
        if not isinstance(token, str) or not _TOKEN.fullmatch(token):
            raise ValueError("Invalid bot token configuration")
        if not isinstance(secret, str) or not _SECRET.fullmatch(secret):
            raise ValueError("Invalid webhook secret configuration")
        if type(owner) is not int or owner <= 0:
            raise ValueError("owner_user_id must be a positive numeric Telegram user ID")
        return cls(token, secret, owner)


class Telegram:
    def __init__(self, token: str):
        self.token = token

    def call(self, method: str, payload: dict) -> Any:
        # Never expose URL/token, response body, or signed asset links in exceptions.
        request = urllib.request.Request(
            f"https://api.telegram.org/bot{self.token}/{method}",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                result = json.loads(response.read(256 * 1024))
        except urllib.error.HTTPError as exc:
            code = exc.code
            exc.close()
            if 400 <= code < 500:
                raise TelegramRejected(f"Telegram rejected {method} (HTTP {code})") from None
            raise TelegramUncertain(f"Telegram {method} outcome uncertain") from None
        except Exception:
            raise TelegramUncertain(f"Telegram {method} outcome uncertain") from None
        if not isinstance(result, dict) or result.get("ok") is not True:
            raise TelegramRejected(f"Telegram rejected {method}")
        return result.get("result")

    def text(self, chat_id: int, text: str, **extra: Any) -> Any:
        return self.call("sendMessage", {
            "chat_id": chat_id, "text": text,
            "link_preview_options": {"is_disabled": True}, **extra,
        })


def require_safe(value: Any) -> str:
    if not isinstance(value, str) or not _SAFE.fullmatch(value) or value in {".", ".."}:
        raise ValueError("Invalid review metadata")
    return value


def validate_review(payload: dict) -> dict:
    """Only the QA-passed recurring pilot project/run-specific S3 prefix is accepted."""
    if payload.get("status") != "PASS" or payload.get("review_state") != "pending_human_review":
        raise ValueError("Review is not ready")
    if payload.get("publication_enabled") is not False:
        raise ValueError("Factory publication guard must remain false")
    if payload.get("project_id") != PROJECT:
        raise ValueError("Project not enabled for Telegram pilot")
    period = require_safe(payload.get("period"))
    if not re.fullmatch(r"20[0-9]{2}-(0[1-9]|1[0-2])", period):
        raise ValueError("Invalid monthly period")
    batch = require_safe(payload.get("source_batch_id"))
    review_id = payload.get("review_id")
    if not isinstance(review_id, str) or not _ID.fullmatch(review_id):
        raise ValueError("Invalid review ID")
    run_id, attempt = review_id.split("-")
    prefix = f"{REVIEW_PREFIX}period={period}/source_batch={batch}/github_run={run_id}/github_attempt={attempt}"
    if payload.get("review_uri") != f"s3://{SOURCE_BUCKET}/{prefix}":
        raise ValueError("Review URI does not match exact run and attempt")
    zip_name = require_safe(payload.get("zip_name"))
    if not zip_name.endswith(".zip"):
        raise ValueError("Expected ZIP asset")
    digest = payload.get("zip_sha256")
    if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ValueError("Invalid ZIP checksum")
    slides = payload.get("slide_count")
    qa = payload.get("qa")
    if (type(slides) is not int or slides != 55 or not isinstance(qa, dict)
            or type(qa.get("failed")) is not int or qa["failed"] != 0
            or type(qa.get("passed")) is not int or qa["passed"] != slides):
        raise ValueError("Pilot requires 55 passed slides and zero failures")
    return {
        "review_id": review_id, "project_id": PROJECT, "period": period,
        "source_batch_id": batch, "prefix": prefix, "zip_name": zip_name,
        "zip_sha256": digest, "slide_count": slides, "qa_passed": qa["passed"],
        "run_id": run_id, "attempt": attempt, "review_state": "pending_human_review",
    }


def owner_key(owner: int) -> str:
    return f"OWNER#{owner}"


def review_key(owner: int, review_id: str) -> dict:
    run_id, attempt = review_id.split("-")
    return {"pk": owner_key(owner), "sk": f"REVIEW#{int(run_id):020d}#{int(attempt):06d}"}


def _conditional_failure(exc: Exception) -> bool:
    return getattr(exc, "response", {}).get("Error", {}).get("Code") == "ConditionalCheckFailedException"


def register_review(table, owner: int, record: dict) -> tuple[dict, bool]:
    key = review_key(owner, record["review_id"])
    item = {
        **key, **record, "delivery_state": "sending",
        "created_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    try:
        table.put_item(Item=item, ConditionExpression="attribute_not_exists(pk)")
        return item, True
    except Exception as exc:
        if not _conditional_failure(exc):
            raise
    existing = table.get_item(Key=key, ConsistentRead=True).get("Item")
    if not existing or any(existing.get(k) != v for k, v in record.items()):
        raise ValueError("Existing review identity is bound to different metadata")
    return existing, False


def review_links(s3, review: dict) -> dict:
    keys = {
        "overview": "contact_sheets/five_slide_overview.jpg",
        "zip": review["zip_name"], "qa": "qa_summary.csv", "manifest": "run_manifest.json",
    }
    return {
        name: s3.generate_presigned_url("get_object", Params={
            "Bucket": SOURCE_BUCKET, "Key": f"{review['prefix']}/{path}"
        }, ExpiresIn=LINK_TTL)
        for name, path in keys.items()
    }


def send_review(api: Telegram, s3, owner: int, record: dict) -> str:
    links = review_links(s3, record)
    label = f"Party Speech Breakdown — {record['period']}\nReview {record['review_id']}\n{record['slide_count']} slides · QA passed"
    message = (
        f"{label}\n\nTelegram pilot: review only. No approval or scheduling occurs here. "
        f"Use /review {record['review_id']} to refresh links (15 min).\n"
        f"Use /feedback {record['review_id']} your notes to save feedback."
    )
    markup = {"inline_keyboard": [
        [{"text": "Full-resolution ZIP", "url": links["zip"]}],
        [{"text": "Overview", "url": links["overview"]}, {"text": "QA summary", "url": links["qa"]}],
    ]}
    fallback = {"reply_markup": markup}
    try:
        api.call("sendPhoto", {"chat_id": owner, "photo": links["overview"],
                              "caption": message, **fallback})
        return "photo"
    except TelegramRejected:
        api.text(owner, message, **fallback)
        return "links"


def deliver(table, s3, api: Telegram, owner: int, payload: dict) -> dict:
    record = validate_review(payload)
    # Check exact bundle and overview exist before reserving notification.
    for path in (record["zip_name"], "contact_sheets/five_slide_overview.jpg",
                 "qa_summary.csv", "run_manifest.json"):
        s3.head_object(Bucket=SOURCE_BUCKET, Key=f"{record['prefix']}/{path}")
    # Stream the exact ZIP; bind review identity to its bytes, not a mutable branch or pointer.
    obj = s3.get_object(Bucket=SOURCE_BUCKET, Key=f"{record['prefix']}/{record['zip_name']}")
    body = obj["Body"]
    try:
        digest = hashlib.sha256()
        while chunk := body.read(1024 * 1024):
            digest.update(chunk)
    finally:
        body.close()
    if digest.hexdigest() != record["zip_sha256"]:
        raise ValueError("Review ZIP checksum mismatch")
    # Register before delivery: concurrent/retried invokes may not notify twice.
    record, fresh = register_review(table, owner, record)
    if not fresh:
        return {"review_id": record["review_id"], "delivery_state": record["delivery_state"],
                "duplicate": True}
    key = review_key(owner, record["review_id"])
    try:
        method = send_review(api, s3, owner, record)
    except Exception:
        # It is unsafe to claim the send failed definitively or to auto-resend.
        table.update_item(Key=key, UpdateExpression="SET delivery_state = :state",
                          ExpressionAttributeValues={":state": "needs_attention"})
        raise RuntimeError("Telegram review delivery needs attention; inspect /pending") from None
    table.update_item(Key=key, UpdateExpression="SET delivery_state = :state, delivery_method = :method",
                      ExpressionAttributeValues={":state": "sent", ":method": method})
    return {"review_id": record["review_id"], "delivery_state": "sent", "method": method}


def _response(status: int, body: str = "") -> dict:
    return {"statusCode": status, "headers": {"content-type": "text/plain"}, "body": body}


def get_review(table, owner: int, review_id: str) -> dict | None:
    if not _ID.fullmatch(review_id):
        return None
    return table.get_item(Key=review_key(owner, review_id), ConsistentRead=True).get("Item")


def webhook(event: dict, config: Config, table, s3, api: Telegram) -> dict:
    headers = {str(k).lower(): str(v) for k, v in (event.get("headers") or {}).items()}
    supplied = headers.get("x-telegram-bot-api-secret-token", "")
    if not hmac.compare_digest(supplied.encode("utf-8"), config.webhook_secret.encode("utf-8")):
        return _response(403)
    if event.get("requestContext", {}).get("http", {}).get("method") != "POST":
        return _response(405)
    try:
        raw = event.get("body") or ""
        if not isinstance(raw, str) or len(raw) > 65536:
            return _response(400)
        if event.get("isBase64Encoded"):
            raw = base64.b64decode(raw, validate=True).decode("utf-8")
        update = json.loads(raw)
        if not isinstance(update, dict):
            return _response(400)
    except (ValueError, TypeError, UnicodeError):
        return _response(400)
    msg = update.get("message")
    if not isinstance(msg, dict):
        return _response(200)
    chat, sender = msg.get("chat"), msg.get("from")
    if not isinstance(chat, dict) or not isinstance(sender, dict):
        return _response(200)
    if (chat.get("type") != "private" or chat.get("id") != config.owner_id
            or sender.get("id") != config.owner_id or sender.get("is_bot") is True):
        return _response(200)  # silently ignore all non-owner messages
    text = msg.get("text")
    if not isinstance(text, str):
        return _response(200)
    parts = text.strip().split(maxsplit=2)
    command = parts[0] if parts else ""
    owner = config.owner_id
    if command in {"/start", "/help"}:
        api.text(owner, "EirePolitic Director — review pilot.\n/pending — recent reviews\n"
                 "/review RUN-ATTEMPT — refresh preview\n/feedback RUN-ATTEMPT your notes — save notes\n"
                 "Approval, scheduling and automatic revision are not enabled yet.")
    elif command == "/pending":
        rows = table.query(KeyConditionExpression="pk = :pk AND begins_with(sk, :prefix)",
                           ExpressionAttributeValues={":pk": owner_key(owner), ":prefix": "REVIEW#"},
                           ScanIndexForward=False, Limit=10, ConsistentRead=True).get("Items", [])
        lines = [f"{r['review_id']} · {r['period']} · {r['delivery_state']}" for r in rows]
        api.text(owner, "Recent pilot reviews (latest 10):\n" + ("\n".join(lines) or "None yet."))
    elif command == "/review" and len(parts) == 2:
        record = get_review(table, owner, parts[1])
        if record is None:
            api.text(owner, "Review not found.")
        else:
            send_review(api, s3, owner, record)
    elif command == "/feedback" and len(parts) == 3:
        record = get_review(table, owner, parts[1])
        update_id = update.get("update_id")
        note = parts[2].strip()
        if record is None or not note or len(note) > 4000 or type(update_id) is not int:
            api.text(owner, "Use /feedback RUN-ATTEMPT your notes (up to 4000 characters).")
        else:
            item = {"pk": owner_key(owner), "sk": f"FEEDBACK#{update_id}",
                    "review_id": record["review_id"], "note": note,
                    "review_zip_sha256": record["zip_sha256"],
                    "created_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds")}
            try:
                table.put_item(Item=item, ConditionExpression="attribute_not_exists(pk)")
            except Exception as exc:
                if not _conditional_failure(exc):
                    raise
            api.text(owner, f"Feedback saved for {record['review_id']}. Automatic rework is not connected yet.")
    else:
        api.text(owner, "Review-only pilot. Use /help for supported commands.")
    return _response(200)


def lambda_handler(event, context):
    import boto3

    secret = boto3.client("secretsmanager").get_secret_value(SecretId=os.environ["BOT_SECRET_ARN"])
    config = Config.load(json.loads(secret["SecretString"]))
    api = Telegram(config.token)
    table = boto3.resource("dynamodb").Table(os.environ["REVIEW_TABLE"])
    s3 = boto3.client("s3", region_name=os.environ["SOURCE_S3_REGION"])
    # Public HTTP always takes the webhook path, never internal administrative dispatch.
    if "requestContext" in event:
        return webhook(event, config, table, s3, api)
    if event.get("action") == "deliver_review":
        return deliver(table, s3, api, config.owner_id, event["review"])
    if event.get("action") == "configure_webhook":
        result = api.call("setWebhook", {"url": os.environ["WEBHOOK_URL"],
                                         "secret_token": config.webhook_secret,
                                         "allowed_updates": ["message"], "max_connections": 3})
        return {"configured": result is True}
    if event.get("action") == "smoke":
        api.text(config.owner_id, "EirePolitic Telegram review pilot connected. Send /help. No publishing enabled.")
        return {"status": "sent"}
    raise ValueError("Unsupported internal action")
