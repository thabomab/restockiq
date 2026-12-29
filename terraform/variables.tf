variable "aws_region" {
  description = "AWS region used for the forecast pipeline."
  type        = string
  default     = "us-east-1"
}

variable "name_prefix" {
  description = "Prefix used for provisioned resource names."
  type        = string
  default     = "restockiq"
}

variable "schedule_expression" {
  description = "EventBridge schedule that queues forecast work."
  type        = string
  default     = "rate(1 day)"
}

