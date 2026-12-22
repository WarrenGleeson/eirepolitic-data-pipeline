# Telegram review pilot (staged, not production approval)

## Boundary and migration

This is the first implementation slice of the approved Telegram review migration.
It adds a private operator chat for the existing monthly Party Speech Breakdown
recurring review workflow. It does not replace SES yet or modify the existing
publication ledger, standard publication workflow, publisher Lambda, or
EventBridge schedules. The pilot role has no publication/scheduler permissions.

Telegram delivery is opt-in (`send_review_telegram: false` by default). The
existing recurring factory guard `publication_enabled=false` remains mandatory.
The pilot accepts only the current 55-slide, QA-passed monthly project. Other
series and manual/generic renders are planned after the initial canary.

The exact rendered ZIP is bound to a run/attempt ID and SHA-256, verified against
S3 before sending, and recorded in the separate `eirepolitic-telegram-review-pilot`
DynamoDB queue. The extra `github_attempt=` suffix is used only on pilot-enabled
runs to avoid overwriting a review on workflow retry. Run-specific storage is a convention, not S3 Object Lock; the later approval
adapter must re-verify the exact approved bytes before any publication. Signed links expire after
15 minutes; the bot regenerates them on demand. Telegram may compress the
overview, so inspect the full-resolution ZIP when details matter.

The owner may save notes for a review using `/feedback RUN-ATTEMPT notes`.
This records notes and the reviewed ZIP checksum; the notes are not yet
dispatched to Overlord. No Telegram command approves, schedules or publishes.
The queue lists the 10 latest pilot records, not the production publication
calendar. There is intentionally no automatic notification retry after an
ambiguous Telegram response; use the bot's /pending and /review to recover.

## Secure setup (one-time, owner performs this)

1. In Telegram, open the verified @BotFather bot, use `/newbot`, choose
   EirePolitic Director and a unique username ending in bot. Do not start using
   an existing unrelated bot. Keep the token private.
2. In the AWS account running the EirePolitic publishing system, open CloudShell
   in **US East (Ohio), us-east-2**.
3. Run `process/setup_telegram_review_pilot.py` interactively from the reviewed
   pilot branch. It asks for the token without echoing it, challenges the owner
   to send a random private /start message, verifies the matching numeric
   sender/chat ID, and creates the secret
   `eirepolitic/telegram/review-pilot` with a random webhook secret. It refuses
   to overwrite an existing secret or reuse a bot with a webhook. It stores
   only the credentials in Secrets Manager (default AWS managed encryption),
   never in GitHub, console output or source. Do not paste the token into chat
   or a terminal command.
4. If CloudShell cannot use the helper, manually create the same Secrets
   Manager JSON secret with fields `bot_token`, `webhook_secret` (random
   32+ ASCII URL-safe characters), and `owner_user_id` (numeric positive
   Telegram ID verified independently). Never store credentials as action inputs,
   variables, deployment parameters, or repo files.

The helper uses an interactive terminal; don't run it in Actions or a recording.
Only the webhook receives updates, and it validates the Telegram secret header
and the configured numeric private chat/user ID. Group messages and users not
on the allowlist are ignored. The API Gateway route can only POST to
`/telegram`, with throttling. The Lambda's internal operator actions are
available only to IAM-authorized direct invokers, not the HTTP route.

## Staged deployment and acceptance

Use the `Instagram Telegram review pilot` workflow
(`.github/workflows/instagram_telegram_review_pilot.yml`) after reviewing CI and merging the workflow to the default branch. GitHub
requires a new workflow to exist on the default branch before manual dispatch.
All deploy operations remain explicit:

1. `validate` is local unit tests plus CloudFormation schema validation.
2. `deploy` creates/updates **only** the separate pilot CloudFormation stack,
   least-privilege bot role, review table, Lambda, and HTTPS API Gateway route.
   It reads the secret ARN (not value) and packages code in the existing
   deployment bucket. It does not register the webhook or send messages.
3. Test invalid/missing webhook header receives 403, no message is sent and the
   pilot cannot invoke publisher or schedule. Never place the header value in
   terminal commands or logs.
4. `configure_webhook` sets the Telegram webhook with the secret header and
   `allowed_updates=[message]`. This action must be deliberate. Then
   `smoke` sends exactly one owner-only test message. The owner can try
   `/help`. Verify someone else messaging the bot receives no review data.
5. For the first actual review, manually run
   `instagram_factory_recurring.yml` on the pilot branch with
   `project_id=party_issue_monthly_profile_v2`, a confirmed valid completed
   period, **send_review_email=false**, **send_review_telegram=true**.
   The render job uses its existing AWS credentials. Verify they have
   `lambda:InvokeFunction` specifically on the pilot function; if denied,
   report it and grant only that permission via reviewed IAM change (do not
   give the factory an administrator role). The bot must show a review image
   or links, with no production approval or schedule.
6. Verify /pending, /review RUN-ATTEMPT (new 15-minute links),
   /feedback RUN-ATTEMPT notes, and repeated delivery of the same run.
   Verify publication inventory and existing email configuration unchanged.

New pilot costs are AWS Lambda/API Gateway, DynamoDB on-demand, Secrets Manager,
S3 deployment/review storage, and logging. No new always-on server. Actual live
deployment and owner pairing are acceptance gates, not implied by merging code.
Manual clean-up is subject to separate approval; the DynamoDB table is retained
on stack deletion for audit/feedback records.

## Next approved slices

- Extend delivery to all generic factory renders using immutable assets,
  exact caption/options, and a shared manifest/review identity; add per-carousel
  and full-resolution image viewing in Telegram.
- Add a clean approval/schedule adapter for the canonical publication path and
  its exact fingerprint; reject superseded/stale revisions and duplicate
  approvals, check schedule inventory before proposing a slot, present the
  exact schedule and explicit confirmation. Only then enable approval buttons.
  For the recurring party batch, preserve the party-level schedule semantics
  of `publishing/review_approval_lambda.py` rather than treating 55 slides as
  one carousel.
- Add Overlord-backed revision work and return the replacement review. A new
  version invalidates previous approval; feedback is not an instruction to
  bypass repository policies or publishing gates.
- Once verified, cut over recurring notifications/approval to Telegram and
  retain email as operational fallback, never independent simultaneous
  approval paths.
