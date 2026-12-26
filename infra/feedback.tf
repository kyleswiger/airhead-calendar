# --- Feedback: notes from the family to the maintainer -------------------------
#
# docs/FEEDBACK-CONTRACT.md. A signed-in family member sends a note from the phone
# form or by asking the agent; the backend stores it in the table and publishes it
# here, and SNS emails it to the one address subscribed below. The topic's second
# subscriber is the triage function (triage.tf, docs/FEEDBACK-TRIAGE-CONTRACT.md),
# which treats the message only as a wake-up and reads the note from the table.
#
# The topic always exists (it costs nothing idle) so both functions always have
# somewhere to publish; whether anyone hears about it is the subscription, which
# exists only once `feedback_email` is set. Until then notes are stored and read
# with `python -m airhead.admin list-feedback`.

resource "aws_sns_topic" "feedback" {
  name = "${var.project}-feedback"

  # No `kms_master_key_id`, on purpose. One subscriber is email, so every
  # message leaves SNS as plaintext SMTP within a second of arriving; at-rest
  # encryption of a pass-through topic would add nothing to that, and it would
  # mean granting kms:GenerateDataKey*/kms:Decrypt to the two function roles
  # that iam.tf deliberately keeps free of any KMS grant. Publishing is still
  # TLS, and the topic policy is the default: this account's principals only.
}

# Email subscriptions are confirmed by a link SNS mails to the address. Until it is
# clicked the subscription is "pending" and delivers nothing, and Terraform cannot
# confirm it for you. An unconfirmed subscription also cannot be deleted through
# the API (it expires on its own after a few days), so a typo here is fixed by
# correcting the variable and applying again, not by a destroy.
resource "aws_sns_topic_subscription" "feedback_email" {
  count = var.feedback_email == "" ? 0 : 1

  topic_arn = aws_sns_topic.feedback.arn
  protocol  = "email"
  endpoint  = var.feedback_email
}

# One statement, attached to both roles: `POST /family/api/feedback` runs in the
# api function and the agent's `send_feedback` tool runs in the agent function.
# Publish on this one topic and nothing else under sns:*.
data "aws_iam_policy_document" "feedback_publish" {
  statement {
    sid       = "PublishFeedback"
    effect    = "Allow"
    actions   = ["sns:Publish"]
    resources = [aws_sns_topic.feedback.arn]
  }
}

resource "aws_iam_role_policy" "api_feedback" {
  name   = "feedback"
  role   = aws_iam_role.api.id
  policy = data.aws_iam_policy_document.feedback_publish.json
}

resource "aws_iam_role_policy" "agent_feedback" {
  name   = "feedback"
  role   = aws_iam_role.agent.id
  policy = data.aws_iam_policy_document.feedback_publish.json
}
