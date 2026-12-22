# Calendar import (docs/IMPORT-CONTRACT.md): a family member sends a link, a PDF or a
# photo of a calendar; a background job reads it with the model and proposes events for
# review on the phone. Three pieces live here: a short-lived upload bucket, the worker
# function, and the grants that let the api and agent functions hand it a job.
#
# The worker is its own function, not a second handler on the agent function, because
# reading a year of school calendar takes minutes and the agent function is capped
# below API Gateway's 30 s ceiling. Nothing invokes this one through API Gateway.

# --- upload bucket -----------------------------------------------------------

# Browsers upload straight to this bucket with a presigned POST from the api function,
# so files never pass through API Gateway (10 MB) or a Lambda payload (6 MB).
resource "aws_s3_bucket" "imports" {
  bucket = "${var.project}-imports-${data.aws_caller_identity.current.account_id}"
}

resource "aws_s3_bucket_public_access_block" "imports" {
  bucket = aws_s3_bucket.imports.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "imports" {
  bucket = aws_s3_bucket.imports.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

# No versioning, on purpose: these are a family's photos and school paperwork, held
# only until the job has read them. The worker deletes them when it finishes; this
# rule is the backstop for a job that died first. A versioned bucket would keep a
# "deleted" copy until a second rule expired it.
resource "aws_s3_bucket_lifecycle_configuration" "imports" {
  bucket = aws_s3_bucket.imports.id

  rule {
    id     = "expire-uploads"
    status = "Enabled"

    filter {}

    expiration {
      days = 1
    }

    abort_incomplete_multipart_upload {
      days_after_initiation = 1
    }
  }
}

# The presigned POST comes from the site's origin and nowhere else. The policy in the
# presigned form already pins key, type and size; this only decides which page may send it.
resource "aws_s3_bucket_cors_configuration" "imports" {
  bucket = aws_s3_bucket.imports.id

  cors_rule {
    allowed_origins = ["https://${local.fqdn}"]
    allowed_methods = ["POST"]
    allowed_headers = ["*"]
    max_age_seconds = 3000
  }
}

data "aws_iam_policy_document" "imports_bucket_tls" {
  statement {
    sid     = "DenyInsecureTransport"
    effect  = "Deny"
    actions = ["s3:*"]
    resources = [
      aws_s3_bucket.imports.arn,
      "${aws_s3_bucket.imports.arn}/*",
    ]

    principals {
      type        = "*"
      identifiers = ["*"]
    }

    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_s3_bucket_policy" "imports" {
  bucket = aws_s3_bucket.imports.id
  policy = data.aws_iam_policy_document.imports_bucket_tls.json

  depends_on = [aws_s3_bucket_public_access_block.imports]
}

# --- worker function ---------------------------------------------------------

resource "aws_cloudwatch_log_group" "imports" {
  name              = "/aws/lambda/${var.project}-import"
  retention_in_days = var.log_retention_days
}

resource "aws_iam_role" "imports" {
  name               = "${var.project}-import"
  description        = "Execution role for the ${var.project} import Lambda (reads a shared calendar, proposes events)."
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
}

data "aws_iam_policy_document" "imports_logs" {
  statement {
    sid       = "WriteOwnLogStreams"
    effect    = "Allow"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.imports.arn}:*"]
  }
}

# Read what was uploaded, then delete it. No PutObject: the worker never writes here.
data "aws_iam_policy_document" "imports_uploads_read" {
  statement {
    sid       = "ReadAndDeleteUploads"
    effect    = "Allow"
    actions   = ["s3:GetObject", "s3:DeleteObject"]
    resources = ["${aws_s3_bucket.imports.arn}/imports/*"]
  }

  # Without ListBucket a missing key reads as 403, which is indistinguishable from a
  # broken grant. With it, "not uploaded" is a clean 404.
  statement {
    sid       = "ListUploads"
    effect    = "Allow"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.imports.arn]

    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["imports/*"]
    }
  }
}

resource "aws_iam_role_policy" "imports_logs" {
  name   = "logs"
  role   = aws_iam_role.imports.id
  policy = data.aws_iam_policy_document.imports_logs.json
}

# Same table access and the same single model as the agent function; the documents
# are reused so the three roles cannot drift apart.
resource "aws_iam_role_policy" "imports_dynamodb" {
  name   = "dynamodb"
  role   = aws_iam_role.imports.id
  policy = data.aws_iam_policy_document.agent_dynamodb.json
}

resource "aws_iam_role_policy" "imports_bedrock" {
  name   = "bedrock"
  role   = aws_iam_role.imports.id
  policy = data.aws_iam_policy_document.agent_bedrock.json
}

resource "aws_iam_role_policy" "imports_uploads" {
  name   = "uploads"
  role   = aws_iam_role.imports.id
  policy = data.aws_iam_policy_document.imports_uploads_read.json
}

resource "aws_lambda_function" "imports" {
  function_name = "${var.project}-import"
  description   = "Reads a shared calendar (link, PDF, photo) for ${var.project} and proposes events for review."
  role          = aws_iam_role.imports.arn

  handler = "airhead.imports.worker.handler"
  runtime = "python3.12"

  architectures = ["arm64"]

  memory_size = var.import_memory_mb

  # Invoked asynchronously, never through API Gateway, so the 30 s ceiling that binds
  # the other two functions does not apply here.
  timeout = var.import_timeout_seconds

  # A spend cap, like agent_reserved_concurrency: each run is one long model call.
  reserved_concurrent_executions = var.import_reserved_concurrency

  # One artifact for all three functions; CI owns the code (see the note on the api
  # function above in lambda.tf).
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

      AIRHEAD_FAMILY_HOUSEHOLD_ID = var.family_household_id

      AIRHEAD_IMPORT_BUCKET     = aws_s3_bucket.imports.bucket
      AIRHEAD_IMPORT_MODEL      = var.agent_model
      AIRHEAD_IMPORT_EFFORT     = var.import_effort
      AIRHEAD_IMPORT_MAX_TOKENS = tostring(var.import_max_tokens)
    }
  }

  logging_config {
    log_format = "JSON"
    log_group  = aws_cloudwatch_log_group.imports.name
  }

  depends_on = [aws_cloudwatch_log_group.imports]
}

# Lambda retries a failed asynchronous invocation twice by default. Here that would
# mean paying for the same long model call three times; the job row records the
# failure and the person can simply try again.
resource "aws_lambda_function_event_invoke_config" "imports" {
  function_name = aws_lambda_function.imports.function_name

  maximum_retry_attempts       = 0
  maximum_event_age_in_seconds = 600
}

# --- grants for the two functions that start a job ---------------------------

# The api function signs the upload form (a presigned POST carries the signer's own
# PutObject right), checks the upload arrived by listing the import's prefix, and starts
# the job. It never reads or deletes a file: that is the worker's.
data "aws_iam_policy_document" "api_imports" {
  statement {
    sid       = "SignUploads"
    effect    = "Allow"
    actions   = ["s3:PutObject"]
    resources = ["${aws_s3_bucket.imports.arn}/imports/*"]
  }

  statement {
    sid       = "ListUploads"
    effect    = "Allow"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.imports.arn]

    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["imports/*"]
    }
  }

  statement {
    sid       = "StartImportJob"
    effect    = "Allow"
    actions   = ["lambda:InvokeFunction"]
    resources = [aws_lambda_function.imports.arn]
  }
}

# The agent starts link-only imports (its `start_import` tool); it never touches uploads.
data "aws_iam_policy_document" "agent_imports" {
  statement {
    sid       = "StartImportJob"
    effect    = "Allow"
    actions   = ["lambda:InvokeFunction"]
    resources = [aws_lambda_function.imports.arn]
  }
}

resource "aws_iam_role_policy" "api_imports" {
  name   = "imports"
  role   = aws_iam_role.api.id
  policy = data.aws_iam_policy_document.api_imports.json
}

resource "aws_iam_role_policy" "agent_imports" {
  name   = "imports"
  role   = aws_iam_role.agent.id
  policy = data.aws_iam_policy_document.agent_imports.json
}
