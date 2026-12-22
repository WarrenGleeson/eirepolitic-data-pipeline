import hashlib
import io
import json
import unittest

from publishing import telegram_review as bot


OWNER = 12345
CONFIG = bot.Config("12345:abcdefghijklmnopqrstuvwxyz", "secret_key_abcdefghijklmnopqrstuvwxyz", OWNER)
ZIP = b"test archive bytes"
PAYLOAD = {
    "status": "PASS", "review_state": "pending_human_review", "publication_enabled": False,
    "project_id": bot.PROJECT, "period": "2026-11", "source_batch_id": "batch-1",
    "review_id": "123456-1", "review_uri": (
        f"s3://{bot.SOURCE_BUCKET}/{bot.REVIEW_PREFIX}"
        "period=2026-11/source_batch=batch-1/github_run=123456/github_attempt=1"
    ),
    "zip_name": "monthly.zip", "zip_sha256": hashlib.sha256(ZIP).hexdigest(),
    "slide_count": 55, "qa": {"passed": 55, "failed": 0},
}


class ConditionalFailure(Exception):
    response = {"Error": {"Code": "ConditionalCheckFailedException"}}


class Table:
    def __init__(self):
        self.items = {}

    def put_item(self, Item, ConditionExpression):
        assert ConditionExpression == "attribute_not_exists(pk)"
        key = Item["pk"], Item["sk"]
        if key in self.items:
            raise ConditionalFailure()
        self.items[key] = dict(Item)

    def get_item(self, Key, ConsistentRead):
        return {"Item": self.items.get((Key["pk"], Key["sk"]))}

    def update_item(self, Key, UpdateExpression, ExpressionAttributeValues):
        item = self.items[(Key["pk"], Key["sk"])]
        item["delivery_state"] = ExpressionAttributeValues[":state"]
        if ":method" in ExpressionAttributeValues:
            item["delivery_method"] = ExpressionAttributeValues[":method"]

    def query(self, **kwargs):
        values = kwargs["ExpressionAttributeValues"]
        return {"Items": [v for (pk, sk), v in self.items.items()
                          if pk == values[":pk"] and sk.startswith(values[":prefix"])]}


class S3:
    def __init__(self, data=ZIP):
        self.data = data
        self.signed = []
        self.heads = []

    def head_object(self, **kwargs):
        self.heads.append(kwargs)

    def get_object(self, **kwargs):
        return {"Body": io.BytesIO(self.data)}

    def generate_presigned_url(self, operation, Params, ExpiresIn):
        self.signed.append((operation, Params, ExpiresIn))
        return f"https://example.test/{Params['Key']}"


class API:
    def __init__(self, failure=None):
        self.calls = []
        self.failure = failure

    def call(self, method, payload):
        self.calls.append((method, payload))
        if method == "sendPhoto" and self.failure:
            raise self.failure
        return {"message_id": 1}

    def text(self, chat_id, text, **extra):
        return self.call("sendMessage", {"chat_id": chat_id, "text": text, **extra})


def event(text, *, owner=OWNER, chat_type="private", secret=CONFIG.webhook_secret,
          chat_id=OWNER, update_id=99):
    return {"requestContext": {"http": {"method": "POST"}},
            "headers": {"X-Telegram-Bot-Api-Secret-Token": secret},
            "body": json.dumps({"update_id": update_id, "message": {
                "from": {"id": owner, "is_bot": False}, "chat": {"id": chat_id, "type": chat_type},
                "text": text,
            }})}


class ReviewPilotTests(unittest.TestCase):
    def setUp(self):
        self.table, self.s3, self.api = Table(), S3(), API()

    def notify(self, payload=PAYLOAD):
        return bot.deliver(self.table, self.s3, self.api, OWNER, payload)

    def hook(self, text, **kwargs):
        return bot.webhook(event(text, **kwargs), CONFIG, self.table, self.s3, self.api)

    def test_private_owner_only(self):
        for args, expected in [({"secret": "wrong"}, 403), ({"owner": 42}, 200),
                               ({"chat_id": 42}, 200), ({"chat_type": "group"}, 200)]:
            self.assertEqual(self.hook("/start", **args)["statusCode"], expected)
        self.assertEqual(self.api.calls, [])
        self.assertEqual(self.table.items, {})

    def test_config_validation(self):
        for owner in ("12345", 0, True, None):
            with self.assertRaises(ValueError):
                bot.Config.load({"bot_token": CONFIG.token, "webhook_secret": CONFIG.webhook_secret,
                                 "owner_user_id": owner})

    def test_reject_unreviewable_and_malformed_metadata(self):
        cases = [
            {"publication_enabled": True}, {"publication_enabled": None},
            {"status": "FAIL"}, {"review_state": "approved"}, {"project_id": "other"},
            {"review_id": "123456"}, {"review_id": "123456-2"},
            {"review_uri": "s3://other/batch"}, {"zip_name": "../evil.zip"},
            {"zip_sha256": "not-a-checksum"}, {"period": "2026-13"},
            {"qa": {"passed": 55, "failed": 1}}, {"qa": {"passed": 54, "failed": 0}},
            {"slide_count": 54},
        ]
        for bad in cases:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.notify({**PAYLOAD, **bad})
        self.assertEqual(self.api.calls, [])
        self.assertEqual(self.table.items, {})

    def test_exact_zip_digest(self):
        self.s3.data = b"different bytes"
        with self.assertRaisesRegex(ValueError, "checksum mismatch"):
            self.notify()
        self.assertEqual(self.table.items, {})
        self.assertEqual(self.api.calls, [])

    def test_photo_with_expiring_links_and_dedupe(self):
        result = self.notify()
        self.assertEqual(result["method"], "photo")
        self.assertEqual(self.api.calls[0][0], "sendPhoto")
        self.assertEqual(self.api.calls[0][1]["chat_id"], OWNER)
        self.assertIn("QA passed", self.api.calls[0][1]["caption"])
        self.assertIn("No approval", self.api.calls[0][1]["caption"])
        self.assertTrue(all(ttl == 900 for _, _, ttl in self.s3.signed))
        self.assertTrue(self.notify()["duplicate"])
        self.assertEqual(len(self.api.calls), 1)

    def test_confirmed_photo_rejection_falls_back_to_links(self):
        self.api.failure = bot.TelegramRejected("explicit failure")
        result = self.notify()
        self.assertEqual(result["method"], "links")
        self.assertEqual([c[0] for c in self.api.calls], ["sendPhoto", "sendMessage"])

    def test_uncertain_delivery_never_auto_retries(self):
        self.api.failure = bot.TelegramUncertain("network timeout")
        with self.assertRaisesRegex(RuntimeError, "needs attention"):
            self.notify()
        self.assertEqual(self.notify()["delivery_state"], "needs_attention")
        self.assertEqual(len(self.api.calls), 1)

    def test_review_id_conflict(self):
        self.notify()
        with self.assertRaisesRegex(ValueError, "different metadata"):
            self.notify({**PAYLOAD, "zip_name": "different.zip"})
        self.assertEqual(len(self.api.calls), 1)

    def test_pending_review_and_refresh(self):
        self.notify()
        self.assertEqual(self.hook("/pending")["statusCode"], 200)
        self.assertIn("123456-1", self.api.calls[-1][1]["text"])
        self.hook("/review 123456-1")
        self.assertEqual(self.api.calls[-1][0], "sendPhoto")
        self.hook("/review 999-1")
        self.assertEqual(self.api.calls[-1][1]["text"], "Review not found.")

    def test_feedback_is_bound_to_exact_review_and_duplicate_update(self):
        self.notify()
        self.hook("/feedback 123456-1 Increase slide 3 font size")
        self.hook("/feedback 123456-1 Increase slide 3 font size")
        notes = [v for v in self.table.items.values() if v["sk"].startswith("FEEDBACK#")]
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]["note"], "Increase slide 3 font size")
        self.assertEqual(notes[0]["review_zip_sha256"], PAYLOAD["zip_sha256"])
        self.hook("/feedback 999-1 unknown review", update_id=100)
        self.assertEqual(len(self.table.items), 2)

    def test_approval_and_schedule_are_not_enabled(self):
        self.notify()
        for command in ("/approve 123456-1", "/schedule 123456-1", "approved", "/publish"):
            self.hook(command)
            self.assertIn("Review-only pilot", self.api.calls[-1][1]["text"])
        self.assertEqual(len(self.table.items), 1)
        self.assertEqual(next(iter(self.table.items.values()))["review_state"], "pending_human_review")


if __name__ == "__main__":
    unittest.main()
