output "site_url" {
  description = "Public URL for the kitchen display / PWA."
  value       = "https://${local.fqdn}"
}

output "site_bucket" {
  description = "S3 bucket the frontend build is synced into."
  value       = aws_s3_bucket.site.id
}

output "cloudfront_distribution_id" {
  description = "Needed for cache invalidation after a deploy."
  value       = aws_cloudfront_distribution.site.id
}

output "cloudfront_domain_name" {
  description = "Origin CloudFront hostname, works before DNS propagates."
  value       = aws_cloudfront_distribution.site.domain_name
}

# --- M1: control plane -------------------------------------------------------

# Read off the API rather than the stage: the $default stage's invoke_url carries a
# trailing slash, and the frontend joins paths onto this, so the stage value yields
# `//events`. Same host, no slash.
output "api_base_url" {
  description = "Base URL for the control plane API. The frontend needs this as VITE_API_BASE at build time."
  value       = aws_apigatewayv2_api.api.api_endpoint
}

output "dynamodb_table_name" {
  description = "Single table holding every household entity."
  value       = aws_dynamodb_table.airhead.name
}

output "api_function_name" {
  description = "api Lambda name, for `aws logs tail` and out-of-band code updates."
  value       = aws_lambda_function.api.function_name
}

# --- M2: agent ---------------------------------------------------------------

output "agent_function_name" {
  description = "agent Lambda name, for `aws logs tail` and out-of-band code updates."
  value       = aws_lambda_function.agent.function_name
}

# No key-related outputs. The agent authenticates to Bedrock with its role's SigV4
# credentials; there is no Anthropic API key, no SSM parameter, and no KMS key to name.

output "cognito_user_pool_id" {
  description = "For creating family users: aws cognito-idp admin-create-user --user-pool-id <this> ..."
  value       = aws_cognito_user_pool.family.id
}

output "family_household_id" {
  description = "Pass to `python -m airhead.admin --household` when adding family members."
  value       = var.family_household_id
}

# --- Feedback ------------------------------------------------------------------

output "feedback_topic_arn" {
  description = "SNS topic family feedback is published to (feedback.tf)."
  value       = aws_sns_topic.feedback.arn
}

output "feedback_email_subscribed" {
  description = "Whether an email subscription exists. It still has to be confirmed from the link SNS sends."
  value       = length(aws_sns_topic_subscription.feedback_email) > 0
}

output "import_function_name" {
  description = "Name of the calendar-import worker Lambda (invoked asynchronously by the api and agent functions)."
  value       = aws_lambda_function.imports.function_name
}

output "import_bucket" {
  description = "Short-lived upload bucket for calendar imports. Objects expire after one day."
  value       = aws_s3_bucket.imports.bucket
}

output "triage_function_name" {
  description = "Name of the feedback triage Lambda (invoked by the feedback topic and a daily schedule)."
  value       = aws_lambda_function.triage.function_name
}

output "reminders_function_name" {
  description = "Name of the routine reminders Lambda (invoked every 15 minutes, and by the api function for a test push)."
  value       = aws_lambda_function.reminders.function_name
}
