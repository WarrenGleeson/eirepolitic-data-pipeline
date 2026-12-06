# High Director AWS write capability map

High Director V2 should keep `aws_execute` as the broad escape hatch and expose typed tools for common operations.

## Lambda

Typed backend operation: `lambda_update_function_configuration`

Supported parameters:
- `function_name` (required)
- `description`
- `memory_size`
- `timeout`
- `revision_id`
- `environment` — complete replacement map; requires `revision_id`

Recommended typed tools:
- `aws_update_lambda_configuration`
- `aws_update_lambda_code` -> `aws_execute(service="lambda", action="update_function_code")`
- `aws_publish_lambda_version` -> `aws_execute(service="lambda", action="publish_version")`
- `aws_update_lambda_alias` -> `aws_execute(service="lambda", action="update_alias")`

## DynamoDB

Recommended typed tools over `aws_execute`:
- `aws_put_dynamodb_item` -> `dynamodb.put_item`
- `aws_update_dynamodb_item` -> `dynamodb.update_item`
- `aws_delete_dynamodb_item` -> `dynamodb.delete_item` (destructive confirmation)
- `aws_batch_write_dynamodb_items` -> `dynamodb.batch_write_item`
- `aws_update_dynamodb_table` -> `dynamodb.update_table`

## EventBridge Scheduler

Recommended typed tools:
- `aws_create_scheduler_schedule` -> `scheduler.create_schedule`
- `aws_update_scheduler_schedule` -> `scheduler.update_schedule`
- `aws_delete_scheduler_schedule` -> `scheduler.delete_schedule` (destructive confirmation)

Scheduler updates require the complete required target/schedule fields expected by AWS; callers should read the current schedule first when modifying an existing schedule.

## EventBridge

Recommended typed tools:
- `aws_put_eventbridge_rule` -> `events.put_rule`
- `aws_put_eventbridge_targets` -> `events.put_targets`
- `aws_remove_eventbridge_targets` -> `events.remove_targets` (destructive confirmation)
- `aws_delete_eventbridge_rule` -> `events.delete_rule` (destructive confirmation)
- `aws_enable_eventbridge_rule` -> `events.enable_rule`
- `aws_disable_eventbridge_rule` -> `events.disable_rule`

## S3 and deployment

Recommended typed tools:
- `aws_put_s3_object` -> `s3.put_object`
- `aws_copy_s3_object` -> `s3.copy_object`
- `aws_delete_s3_object` -> `s3.delete_object` (destructive confirmation)
- `aws_update_lambda_code_from_s3` -> `lambda.update_function_code` with `S3Bucket`, `S3Key`, optional `S3ObjectVersion`

## Generic execution policy

`aws_execute` remains available for AWS operations not yet wrapped by typed tools.

- Read-like boto3 methods execute without write confirmation.
- Other methods require `confirm_write=true`.
- delete/remove/terminate/destroy-style methods additionally require `confirm_destructive=true`.
- Responses are sanitized for keys containing secret/password/token/credential/private-key/access-key/session-key patterns and signed URLs.

## Environment variables

Lambda environment replacement is intentionally handled as a complete map because AWS replaces the entire `Variables` object. High Director should obtain the complete intended map from an authoritative source before submitting an environment replacement. The typed operation requires a current `revision_id` for environment changes.
