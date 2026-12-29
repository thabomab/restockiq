data "archive_file" "forecast_worker" {
  type        = "zip"
  source_file = "${path.module}/lambda/handler.py"
  output_path = "${path.module}/build/forecast-worker.zip"
}

resource "aws_dynamodb_table" "forecasts" {
  name         = "${var.name_prefix}-forecasts"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "sku"
  range_key    = "forecast_date"

  attribute {
    name = "sku"
    type = "S"
  }

  attribute {
    name = "forecast_date"
    type = "S"
  }

  point_in_time_recovery {
    enabled = true
  }
}

resource "aws_sqs_queue" "forecast_dlq" {
  name                      = "${var.name_prefix}-forecast-dlq"
  message_retention_seconds = 1209600
  sqs_managed_sse_enabled   = true
}

resource "aws_sqs_queue" "forecast" {
  name                       = "${var.name_prefix}-forecast"
  visibility_timeout_seconds = 180
  sqs_managed_sse_enabled    = true
  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.forecast_dlq.arn
    maxReceiveCount     = 3
  })
}

resource "aws_cloudwatch_event_rule" "forecast_schedule" {
  name                = "${var.name_prefix}-forecast-schedule"
  schedule_expression = var.schedule_expression
}

resource "aws_cloudwatch_event_target" "forecast_queue" {
  rule      = aws_cloudwatch_event_rule.forecast_schedule.name
  target_id = "forecast-sqs"
  arn       = aws_sqs_queue.forecast.arn
  input     = jsonencode({ action = "forecast_refresh_requested" })
  depends_on = [
    aws_sqs_queue_policy.forecast
  ]
}

data "aws_iam_policy_document" "allow_eventbridge_send" {
  statement {
    effect    = "Allow"
    actions   = ["sqs:SendMessage"]
    resources = [aws_sqs_queue.forecast.arn]

    principals {
      type        = "Service"
      identifiers = ["events.amazonaws.com"]
    }

    condition {
      test     = "ArnEquals"
      variable = "aws:SourceArn"
      values   = [aws_cloudwatch_event_rule.forecast_schedule.arn]
    }
  }
}

resource "aws_sqs_queue_policy" "forecast" {
  queue_url = aws_sqs_queue.forecast.id
  policy    = data.aws_iam_policy_document.allow_eventbridge_send.json
}

resource "aws_iam_role" "forecast_worker" {
  name = "${var.name_prefix}-forecast-worker"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow"
      Principal = {
        Service = "lambda.amazonaws.com"
      }
      Action = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy" "forecast_worker" {
  name = "${var.name_prefix}-forecast-worker"
  role = aws_iam_role.forecast_worker.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "${aws_cloudwatch_log_group.forecast_worker.arn}:*"
      },
      {
        Effect = "Allow"
        Action = ["dynamodb:PutItem"]
        Resource = [
          aws_dynamodb_table.forecasts.arn
        ]
      },
      {
        Effect   = "Allow"
        Action   = ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes"]
        Resource = aws_sqs_queue.forecast.arn
      }
    ]
  })
}

resource "aws_cloudwatch_log_group" "forecast_worker" {
  name              = "/aws/lambda/${var.name_prefix}-forecast-worker"
  retention_in_days = 30
}

resource "aws_lambda_function" "forecast_worker" {
  function_name    = "${var.name_prefix}-forecast-worker"
  role             = aws_iam_role.forecast_worker.arn
  handler          = "handler.handle"
  runtime          = "python3.12"
  filename         = data.archive_file.forecast_worker.output_path
  source_code_hash = data.archive_file.forecast_worker.output_base64sha256
  timeout          = 60

  environment {
    variables = {
      FORECAST_TABLE = aws_dynamodb_table.forecasts.name
    }
  }
}

resource "aws_lambda_event_source_mapping" "forecast_queue" {
  event_source_arn        = aws_sqs_queue.forecast.arn
  function_name           = aws_lambda_function.forecast_worker.arn
  batch_size              = 10
  function_response_types = ["ReportBatchItemFailures"]
}

resource "aws_cloudwatch_metric_alarm" "worker_errors" {
  alarm_name          = "${var.name_prefix}-forecast-worker-errors"
  comparison_operator = "GreaterThanOrEqualToThreshold"
  evaluation_periods  = 1
  metric_name         = "Errors"
  namespace           = "AWS/Lambda"
  period              = 300
  statistic           = "Sum"
  threshold           = 1
  alarm_description   = "Forecast Lambda reported one or more errors."

  dimensions = {
    FunctionName = aws_lambda_function.forecast_worker.function_name
  }
}

resource "aws_cloudwatch_metric_alarm" "dead_letter_messages" {
  alarm_name          = "${var.name_prefix}-forecast-dlq-messages"
  comparison_operator = "GreaterThanOrEqualToThreshold"
  evaluation_periods  = 1
  metric_name         = "ApproximateNumberOfMessagesVisible"
  namespace           = "AWS/SQS"
  period              = 300
  statistic           = "Maximum"
  threshold           = 1
  alarm_description   = "Forecast messages are visible in the dead-letter queue."

  dimensions = {
    QueueName = aws_sqs_queue.forecast_dlq.name
  }
}

