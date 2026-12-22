"""Run interactively from AWS CloudShell before deploying the private pilot.

No token, webhook secret, or challenge is written to disk or printed in logs.
Only the dedicated pilot secret is created; an existing secret is never overwritten.
"""
import getpass
import json
import re
import secrets
import subprocess
import sys
import urllib.request

SECRET_NAME = "eirepolitic/telegram/review-pilot"
REGION = "us-east-2"


def telegram(token, method, payload):
    try:
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/{method}",
            data=json.dumps(payload).encode(),
            headers={"content-type": "application/json"}, method="POST",
        )
        with urllib.request.urlopen(req, timeout=20) as response:
            data = json.load(response)
        if data.get("ok") is True:
            return data["result"]
    except Exception:
        pass
    raise RuntimeError(f"Telegram {method} failed; no credential was printed")


def main():
    if not sys.stdin.isatty():
        raise RuntimeError("Run this in an interactive terminal, not CI or a log collector")
    token = getpass.getpass("Paste the NEW bot token privately (input hidden): ").strip()
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]{20,}", token):
        raise RuntimeError("Invalid bot token format")
    bot = telegram(token, "getMe", {})
    if telegram(token, "getWebhookInfo", {}).get("url"):
        raise RuntimeError("This bot already has a webhook; use a new dedicated bot")
    challenge = secrets.token_urlsafe(24)
    print(f"Open @{bot['username']} in a private Telegram chat and send exactly:")
    print(f"/start {challenge}")
    input("Press Enter once that message is sent: ")
    updates = telegram(token, "getUpdates", {"limit": 100, "allowed_updates": ["message"]})
    owners = set()
    for update in updates:
        msg = update.get("message") or {}
        sender = msg.get("from") or {}
        chat = msg.get("chat") or {}
        if (msg.get("text") == f"/start {challenge}" and chat.get("type") == "private"
                and type(sender.get("id")) is int and sender["id"] > 0
                and chat.get("id") == sender["id"] and not sender.get("is_bot")):
            owners.add(sender["id"])
    if len(owners) != 1:
        raise RuntimeError("No unique matching private owner message; rerun and use the new challenge")
    payload = json.dumps({"bot_token": token, "webhook_secret": secrets.token_hex(32),
                          "owner_user_id": owners.pop()})
    result = subprocess.run(
        ["aws", "secretsmanager", "create-secret", "--region", REGION, "--name", SECRET_NAME,
         "--description", "Eirepolitic owner-only Telegram review pilot credentials",
         "--secret-string", "file:///dev/stdin", "--query", "ARN", "--output", "text"],
        input=payload, text=True, capture_output=True,
    )
    if result.returncode:
        raise RuntimeError("AWS secret creation failed. Check permissions or whether the named secret already exists; no existing secret was replaced")
    print(f"Created {SECRET_NAME} in {REGION}. Do not share the token.")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, KeyboardInterrupt) as exc:
        print(f"Setup stopped: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
