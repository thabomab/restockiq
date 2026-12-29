output "forecast_queue_url" {
  description = "URL of the asynchronous forecast queue."
  value       = aws_sqs_queue.forecast.url
}

output "forecast_dlq_url" {
  description = "URL of the forecast dead-letter queue."
  value       = aws_sqs_queue.forecast_dlq.url
}

output "forecast_table_name" {
  description = "DynamoDB forecast read-model table name."
  value       = aws_dynamodb_table.forecasts.name
}

