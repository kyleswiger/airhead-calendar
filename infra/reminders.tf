# Routine push reminders (docs/REMINDERS-CONTRACT.md): every 15 minutes, look for
# routines that have come due and push one notification to the phones of the people
# concerned.
#
# Its own function so that the key that signs pushes has exactly one reader. The api
# function only knows the public half; for a test push it invokes this function.
#
# The private key is NOT a Terraform resource, on purpose: a SecureString managed here
# would put its value in the state file. Create it once by hand; reminders.tf only names it:
#
#   aws ssm put-parameter --type SecureString \
#     --name /airhead/reminders/vapid-private-key --value <base64url, 32 bytes>
#
# Everything below exists whether or not var.vapid_public_key is set. Without it the
# function runs, says "reminders_off" and stops, and the api function's two env vars are
# left unset, which keeps the feature out of the app.

locals {
  # Merged into the api function's environment (lambda.tf). Both or neither: the code
  # treats either one missing as "off". The function's name also tells deploy.yml that
  # this file has been applied.
  reminders_api_env = var.vapid_public_key == "" ? {} : {
    AIRHEAD_VAPID_PUBLIC_KEY   = var.vapid_public_key
    AIRHEAD_REMINDERS_FUNCTION = aws_lambda_function.reminders.function_name
  }
}

resource "aws_cloudwatch_log_group" "reminders" {
  name              = "/aws/lambda/${var.project}-reminders"
  retention_in_days = var.log_retention_days
}

resource "aws_iam_role" "reminders" {
  name               = "${var.project}-reminders"
  description        = "Execution role for the ${var.project} reminders Lambda (pushes routines that are due)."
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
}

data "aws_iam_policy_document" "reminders_logs" {
  statement {
    sid       = "WriteOwnLogStreams"
    effect    = "Allow"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.reminders.arn}:*"]
  }
}

# Reads the roster, the routines and the subscriptions; writes "already sent" markers and
# delivery results; deletes a subscription its push service has forgotten. Base table
# only, no indexes and no transactions.
data "aws_iam_policy_document" "reminders_dynamodb" {
  statement {
    sid    = "ReadRoutinesKeepSubscriptions"
    effect = "Allow"
    actions = [
      "dynamodb:DeleteItem",
      "dynamodb:GetItem",
      "dynamodb:PutItem",
      "dynamodb:Query",
      "dynamodb:UpdateItem",
    ]
    resources = [aws_dynamodb_table.airhead.arn]
  }
}

# The one ssm:GetParameter in this stack, on the one parameter. There is no kms:Decrypt
# because the parameter is encrypted with the account's default key (alias/aws/ssm),
# which lets SSM decrypt for any caller allowed to read the parameter. Creating it with
# `--key-id` and a customer-managed key would need a kms:Decrypt statement here.
data "aws_iam_policy_document" "reminders_private_key" {
  statement {
    sid     = "ReadVapidPrivateKey"
    effect  = "Allow"
    actions = ["ssm:GetParameter"]
    resources = [
      "arn:aws:ssm:${var.region}:${data.aws_caller_identity.current.account_id}:parameter${var.vapid_private_key_param}",
    ]
  }
}

resource "aws_iam_role_policy" "reminders_logs" {
  name   = "logs"
  role   = aws_iam_role.reminders.id
  policy = data.aws_iam_policy_document.reminders_logs.json
}

resource "aws_iam_role_policy" "reminders_dynamodb" {
  name   = "dynamodb"
  role   = aws_iam_role.reminders.id
  policy = data.aws_iam_policy_document.reminders_dynamodb.json
}

resource "aws_iam_role_policy" "reminders_private_key" {
  name   = "vapid-private-key"
  role   = aws_iam_role.reminders.id
  policy = data.aws_iam_policy_document.reminders_private_key.json
}

resource "aws_lambda_function" "reminders" {
  function_name = "${var.project}-reminders"
  description   = "Pushes a notification for each ${var.project} routine that has come due."
  role          = aws_iam_role.reminders.arn

  handler = "airhead.reminders.worker.handler"
  runtime = "python3.12"

  architectures = ["arm64"]

  memory_size = 512

  # A push service gets 10 s to answer and the job wants 35 s in hand before it starts a
  # routine (MIN_ROUTINE_SECONDS in reminders/service.py), so do not lower this.
  timeout = 60

  # One run at a time. The marker already keeps two runs from sending the same reminder;
  # this keeps a test push and a scheduled run from overlapping, and Lambda queues and
  # retries an asynchronous invocation it had to throttle.
  reserved_concurrent_executions = 1

  # Same artifact as the other functions; CI owns the code (see the note on the api
  # function in lambda.tf). No VPC, for the reasons given there.
  filename         = data.archive_file.api.output_path
  source_code_hash = data.archive_file.api.output_base64sha256

  lifecycle {
    ignore_changes = [filename, source_code_hash]
  }

  environment {
    variables = {
      AIRHEAD_TABLE        = aws_dynamodb_table.airhead.name
      AIRHEAD_TZ           = var.household_timezone
      AIRHEAD_LOG_LEVEL    = var.log_level
      AIRHEAD_REPO_BACKEND = "dynamodb"

      # The only household that is ever reminded. The public demo has no subscriptions.
      AIRHEAD_FAMILY_HOUSEHOLD_ID = var.family_household_id

      AIRHEAD_VAPID_PUBLIC_KEY        = var.vapid_public_key
      AIRHEAD_VAPID_PRIVATE_KEY_PARAM = var.vapid_private_key_param
      # Who a push service may contact about these pushes (RFC 8292 `sub`).
      AIRHEAD_VAPID_SUBJECT = "https://${local.fqdn}"
    }
  }

  logging_config {
    log_format = "JSON"
    log_group  = aws_cloudwatch_log_group.reminders.name
  }

  depends_on = [aws_cloudwatch_log_group.reminders]
}

# The schedule is the retry: a failed run is followed by another within 15 minutes, and a
# test push that arrives long after it was asked for helps nobody.
resource "aws_lambda_function_event_invoke_config" "reminders" {
  function_name = aws_lambda_function.reminders.function_name

  maximum_retry_attempts       = 0
  maximum_event_age_in_seconds = 300
}

# --- triggers ----------------------------------------------------------------

# Every 15 minutes, day and night: the time of day is a household setting, and the
# function stops at once outside it.
resource "aws_cloudwatch_event_rule" "reminders" {
  name                = "${var.project}-reminders"
  description         = "Checks for routines that have come due."
  schedule_expression = "rate(15 minutes)"
}

resource "aws_lambda_permission" "reminders_schedule" {
  statement_id  = "AllowReminderSchedule"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.reminders.function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.reminders.arn
}

resource "aws_cloudwatch_event_target" "reminders" {
  rule = aws_cloudwatch_event_rule.reminders.name
  arn  = aws_lambda_function.reminders.arn

  depends_on = [aws_lambda_permission.reminders_schedule]
}

# "Send a test" in the app: the api function hands the push to this one.
data "aws_iam_policy_document" "api_reminders" {
  statement {
    sid       = "StartTestPush"
    effect    = "Allow"
    actions   = ["lambda:InvokeFunction"]
    resources = [aws_lambda_function.reminders.arn]
  }
}

resource "aws_iam_role_policy" "api_reminders" {
  name   = "reminders"
  role   = aws_iam_role.api.id
  policy = data.aws_iam_policy_document.api_reminders.json
}
