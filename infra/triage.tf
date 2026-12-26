# Feedback triage (docs/FEEDBACK-TRIAGE-CONTRACT.md): turns a family member's note into
# a name-free paraphrase in the table's outbox partition, which is the only thing CI is
# allowed to read. The note itself never leaves this account.
#
# Its own function because a sweep makes one model call per note, which does not fit under
# API Gateway's 30 s ceiling, and because saving a note must never wait on it or fail with
# it. Both triggers below mean the same thing, "sweep for untriaged notes"; the event is
# ignored, so a missed or repeated trigger is harmless.

resource "aws_cloudwatch_log_group" "triage" {
  name              = "/aws/lambda/${var.project}-feedback-triage"
  retention_in_days = var.log_retention_days
}

resource "aws_iam_role" "triage" {
  name               = "${var.project}-feedback-triage"
  description        = "Execution role for the ${var.project} feedback triage Lambda (paraphrases notes into the outbox)."
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
}

data "aws_iam_policy_document" "triage_logs" {
  statement {
    sid       = "WriteOwnLogStreams"
    effect    = "Allow"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.triage.arn}:*"]
  }
}

# Not agent_dynamodb, which also allows deletes, transactions and index queries. This
# worker reads the roster and the feedback rows, marks a note, and writes an outbox
# record: four actions on the base table, no indexes. Nothing here can delete a note.
data "aws_iam_policy_document" "triage_dynamodb" {
  statement {
    sid    = "ReadNotesWriteOutbox"
    effect = "Allow"
    actions = [
      "dynamodb:GetItem",
      "dynamodb:PutItem",
      "dynamodb:Query",
      "dynamodb:UpdateItem",
    ]
    resources = [aws_dynamodb_table.airhead.arn]
  }
}

resource "aws_iam_role_policy" "triage_logs" {
  name   = "logs"
  role   = aws_iam_role.triage.id
  policy = data.aws_iam_policy_document.triage_logs.json
}

resource "aws_iam_role_policy" "triage_dynamodb" {
  name   = "dynamodb"
  role   = aws_iam_role.triage.id
  policy = data.aws_iam_policy_document.triage_dynamodb.json
}

# The agent's document, reused: it is already exactly "invoke this one model", and
# var.agent_model is what this function runs, so the two must change together.
resource "aws_iam_role_policy" "triage_bedrock" {
  name   = "bedrock"
  role   = aws_iam_role.triage.id
  policy = data.aws_iam_policy_document.agent_bedrock.json
}

resource "aws_lambda_function" "triage" {
  function_name = "${var.project}-feedback-triage"
  description   = "Paraphrases family feedback for ${var.project} into a name-free outbox record."
  role          = aws_iam_role.triage.arn

  handler = "airhead.triage.worker.handler"
  runtime = "python3.12"

  architectures = ["arm64"]

  memory_size = 512
  timeout     = 120

  # One sweep at a time: two at once would both pick up the same untriaged note and pay
  # for the same paraphrase twice. Lambda queues and retries a throttled asynchronous
  # invocation, so a note that arrives mid-sweep is not lost.
  reserved_concurrent_executions = 1

  # Same artifact as the other functions; CI owns the code (see the note on the api
  # function in lambda.tf).
  filename         = data.archive_file.api.output_path
  source_code_hash = data.archive_file.api.output_base64sha256

  lifecycle {
    ignore_changes = [filename, source_code_hash]
  }

  environment {
    variables = {
      AIRHEAD_TABLE        = aws_dynamodb_table.airhead.name
      AIRHEAD_HOUSEHOLD_ID = var.household_id
      AIRHEAD_TZ           = var.household_timezone
      AIRHEAD_LOG_LEVEL    = var.log_level
      AIRHEAD_REPO_BACKEND = "dynamodb"

      # The household whose notes are swept. Feedback is family-realm only.
      AIRHEAD_FAMILY_HOUSEHOLD_ID = var.family_household_id

      AIRHEAD_TRIAGE_MODEL      = var.agent_model
      AIRHEAD_TRIAGE_MAX_TOKENS = tostring(var.triage_max_tokens)
    }
  }

  logging_config {
    log_format = "JSON"
    log_group  = aws_cloudwatch_log_group.triage.name
  }

  depends_on = [aws_cloudwatch_log_group.triage]
}

# --- triggers ----------------------------------------------------------------

# A new note: the same topic that emails the maintainer (feedback.tf).
resource "aws_lambda_permission" "triage_sns" {
  statement_id  = "AllowFeedbackTopic"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.triage.function_name
  principal     = "sns.amazonaws.com"
  source_arn    = aws_sns_topic.feedback.arn
}

resource "aws_sns_topic_subscription" "feedback_triage" {
  topic_arn = aws_sns_topic.feedback.arn
  protocol  = "lambda"
  endpoint  = aws_lambda_function.triage.arn

  depends_on = [aws_lambda_permission.triage_sns]
}

# Once a day regardless. Publishing a note is best effort, and a failed paraphrase gets
# its one retry in a later sweep; this is what makes both of those eventually happen.
resource "aws_cloudwatch_event_rule" "triage_daily" {
  name                = "${var.project}-feedback-triage-daily"
  description         = "Daily sweep for feedback notes that have not been triaged."
  schedule_expression = "cron(20 9 * * ? *)" # UTC
}

resource "aws_lambda_permission" "triage_schedule" {
  statement_id  = "AllowDailySchedule"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.triage.function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.triage_daily.arn
}

resource "aws_cloudwatch_event_target" "triage_daily" {
  rule = aws_cloudwatch_event_rule.triage_daily.name
  arn  = aws_lambda_function.triage.arn

  depends_on = [aws_lambda_permission.triage_schedule]
}
