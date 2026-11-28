# VOIZ Pacer: production infrastructure (revised after INC-2411).
# ECS Fargate service + SQS dial queue + RDS Postgres + CloudWatch, in ap-south-1.
# The simulator's in-memory asyncio.Queue stands in for the SQS queue below,
# and the SQLite store stands in for RDS. REPORT.md (Part C) explains each change.
#
# Not applied anywhere: checked with `terraform fmt` and `terraform validate` only.
# Assumes an existing VPC whose private subnets route to a NAT gateway (the
# telephony vendor's API is on the public internet).

terraform {
  required_version = ">= 1.6"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
}

provider "aws" {
  region = var.region
  default_tags {
    tags = { service = "voiz-pacer", data_class = "borrower-pii" }
  }
}

# Disaster-recovery region, also in India: replicated database backups only.
provider "aws" {
  alias  = "dr"
  region = var.dr_region
  default_tags {
    tags = { service = "voiz-pacer", data_class = "borrower-pii" }
  }
}

# ---------------------------------------------------------------- inputs
variable "region" {
  type        = string
  default     = "ap-south-1" # borrower data stays in India (RBI digital lending data-localisation)
  description = "AWS region for every resource in this stack."
}

variable "dr_region" {
  type        = string
  default     = "ap-south-2" # Hyderabad: a second Indian region, so recovery never moves data abroad
  description = "Region that receives replicated RDS automated backups."
}

variable "vpc_id" { type = string }

variable "private_subnet_ids" {
  type        = list(string)
  description = "At least two private subnets in different AZs, routed to a NAT gateway."
}

variable "private_route_table_ids" {
  type        = list(string)
  default     = []
  description = "Route tables of the private subnets; enables the free S3 gateway endpoint for ECR layers."
}

variable "image" {
  type        = string
  description = "Container image pinned by digest: <repo>@sha256:<digest>. Tags are mutable."
  validation {
    condition     = can(regex("@sha256:[0-9a-f]{64}$", var.image))
    error_message = "Pin the image by digest (…@sha256:<64 hex>), not by tag."
  }
}

variable "cpu_architecture" {
  type    = string
  default = "ARM64" # Graviton Fargate is ~44% cheaper per vCPU-hour in ap-south-1; build the image for arm64
}

variable "trunk_id" {
  type    = string
  default = "trunk-1"
}

variable "max_concurrency" {
  type        = number
  default     = 40
  description = "Licensed SIP channels on the trunk. Enforced trunk-wide in the database, not per task."
}

variable "channel_seconds_per_start" {
  type        = number
  default     = 136
  description = "Measured channel-seconds per call start (fixed default7: 40 channels at 17.6 starts/min). Re-measure per trunk from CDRs; it sets the stall alarm's expected rate."
}

variable "db_instance_class" {
  type    = string
  default = "db.t4g.small"
}

variable "enable_interface_endpoints" {
  type        = bool
  default     = false
  description = "PrivateLink endpoints for SQS, Secrets Manager, Logs and ECR (~USD 9.5/month each across 2 AZs)."
}

variable "alarm_topic_arn" {
  type        = string
  description = "Existing SNS topic that pages the on-call engineer."
}

data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

locals {
  name       = "voiz-pacer"
  account_id = data.aws_caller_identity.current.account_id
  partition  = data.aws_partition.current.partition
  log_group  = "/ecs/${local.name}"
  metric_ns  = "VOIZ/Pacer"
  # Half the expected starts per 5 min: channel-bound, or capped by 28 admitted per 65 s.
  stall_min_starts = floor(min(var.max_concurrency * 300 / var.channel_seconds_per_start, 300 * 28 / 65) / 2)
  metric_dims = {
    Service = "pacer"
    Trunk   = var.trunk_id
  }
}

# ---------------------------------------------------------------- encryption
resource "aws_kms_key" "pacer" {
  description             = "${local.name}: RDS, Secrets Manager, SQS and CloudWatch Logs"
  enable_key_rotation     = true
  deletion_window_in_days = 30
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "AccountAdmin"
        Effect    = "Allow"
        Principal = { AWS = "arn:${local.partition}:iam::${local.account_id}:root" }
        Action    = "kms:*"
        Resource  = "*"
      },
      {
        Sid       = "CloudWatchLogsForThisLogGroup"
        Effect    = "Allow"
        Principal = { Service = "logs.${var.region}.amazonaws.com" }
        Action    = ["kms:Encrypt", "kms:Decrypt", "kms:ReEncrypt*", "kms:GenerateDataKey*", "kms:Describe*"]
        Resource  = "*"
        Condition = {
          ArnEquals = {
            "kms:EncryptionContext:aws:logs:arn" = "arn:${local.partition}:logs:${var.region}:${local.account_id}:log-group:${local.log_group}"
          }
        }
      },
    ]
  })
}

resource "aws_kms_alias" "pacer" {
  name          = "alias/${local.name}"
  target_key_id = aws_kms_key.pacer.key_id
}

# ---------------------------------------------------------------- secrets
# Values are set out of band (console/CLI by the key owner), never in Terraform,
# so they do not land in state or in Git. The vendor key and DB password that
# were committed in the previous version of this file must be treated as
# compromised and rotated at the vendor and in the database.
resource "aws_secretsmanager_secret" "vendor_api_key" {
  name                    = "${local.name}/vendor-api-key"
  kms_key_id              = aws_kms_key.pacer.arn
  recovery_window_in_days = 7
}

resource "aws_secretsmanager_secret" "db_app" {
  name                    = "${local.name}/db-app"
  description             = "JSON {host, port, dbname, username, password} for the least-privilege app role (not the master user)."
  kms_key_id              = aws_kms_key.pacer.arn
  recovery_window_in_days = 7
}

# ---------------------------------------------------------------- queue
# The queue only carries "this borrower was claimed" notifications; the database
# row (status + claim_seq fencing token + lease) is the source of truth, so a
# duplicate or late delivery is rejected as stale. The consumer deletes the
# message once begin_dial has committed; from then on the row lease and the
# reaper own recovery. Visibility therefore covers admission waits, and it is
# above the 600 s call cap so a long call can never cause a redelivery.
resource "aws_sqs_queue" "dial_dlq" {
  name                              = "${local.name}-dial-dlq"
  message_retention_seconds         = 1209600
  kms_master_key_id                 = aws_kms_key.pacer.arn
  kms_data_key_reuse_period_seconds = 300
}

resource "aws_sqs_queue" "dial_queue" {
  name                              = "${local.name}-dial-queue"
  visibility_timeout_seconds        = 900
  message_retention_seconds         = 43200 # a claim older than a calling day is stale anyway
  receive_wait_time_seconds         = 20
  kms_master_key_id                 = aws_kms_key.pacer.arn
  kms_data_key_reuse_period_seconds = 300
  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.dial_dlq.arn
    maxReceiveCount     = 3
  })
}

resource "aws_sqs_queue_redrive_allow_policy" "dial_dlq" {
  queue_url = aws_sqs_queue.dial_dlq.id
  redrive_allow_policy = jsonencode({
    redrivePermission = "byQueue"
    sourceQueueArns   = [aws_sqs_queue.dial_queue.arn]
  })
}

# ---------------------------------------------------------------- network
resource "aws_security_group" "app" {
  name        = "${local.name}-app"
  description = "Pacer tasks: no inbound; outbound HTTPS and Postgres only"
  vpc_id      = var.vpc_id
}

resource "aws_vpc_security_group_egress_rule" "app_https" {
  security_group_id = aws_security_group.app.id
  description       = "Vendor API and AWS APIs via NAT (narrow with interface endpoints or an egress firewall)"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_vpc_security_group_egress_rule" "app_db" {
  security_group_id            = aws_security_group.app.id
  description                  = "Postgres"
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
  referenced_security_group_id = aws_security_group.db.id
}

resource "aws_security_group" "db" {
  name        = "${local.name}-db"
  description = "RDS: Postgres from pacer tasks only; no egress"
  vpc_id      = var.vpc_id
}

resource "aws_vpc_security_group_ingress_rule" "db_from_app" {
  security_group_id            = aws_security_group.db.id
  description                  = "Postgres from pacer tasks"
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
  referenced_security_group_id = aws_security_group.app.id
}

resource "aws_vpc_endpoint" "s3" {
  count             = length(var.private_route_table_ids) > 0 ? 1 : 0
  vpc_id            = var.vpc_id
  service_name      = "com.amazonaws.${var.region}.s3"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = var.private_route_table_ids
}

resource "aws_security_group" "endpoints" {
  count       = var.enable_interface_endpoints ? 1 : 0
  name        = "${local.name}-endpoints"
  description = "Interface endpoints: HTTPS from pacer tasks"
  vpc_id      = var.vpc_id
}

resource "aws_vpc_security_group_ingress_rule" "endpoints_from_app" {
  count                        = var.enable_interface_endpoints ? 1 : 0
  security_group_id            = aws_security_group.endpoints[0].id
  ip_protocol                  = "tcp"
  from_port                    = 443
  to_port                      = 443
  referenced_security_group_id = aws_security_group.app.id
}

resource "aws_vpc_endpoint" "interface" {
  for_each            = var.enable_interface_endpoints ? toset(["sqs", "secretsmanager", "logs", "ecr.api", "ecr.dkr"]) : toset([])
  vpc_id              = var.vpc_id
  service_name        = "com.amazonaws.${var.region}.${each.key}"
  vpc_endpoint_type   = "Interface"
  subnet_ids          = var.private_subnet_ids
  security_group_ids  = [aws_security_group.endpoints[0].id]
  private_dns_enabled = true
}

# ---------------------------------------------------------------- database
resource "aws_db_subnet_group" "pacer" {
  name       = local.name
  subnet_ids = var.private_subnet_ids
}

resource "aws_db_parameter_group" "pacer" {
  name   = "${local.name}-pg16"
  family = "postgres16"
  parameter {
    name  = "rds.force_ssl"
    value = "1"
  }
  parameter {
    name  = "log_min_duration_statement"
    value = "1000"
  }
}

resource "aws_db_instance" "pacer" {
  identifier                      = "${local.name}-db"
  engine                          = "postgres"
  engine_version                  = "16"
  instance_class                  = var.db_instance_class
  storage_type                    = "gp3"
  allocated_storage               = 20
  max_allocated_storage           = 100
  storage_encrypted               = true
  kms_key_id                      = aws_kms_key.pacer.arn
  db_name                         = "pacer"
  username                        = "pacer_admin"
  manage_master_user_password     = true # RDS keeps the master password in Secrets Manager and rotates it
  master_user_secret_kms_key_id   = aws_kms_key.pacer.key_id
  db_subnet_group_name            = aws_db_subnet_group.pacer.name
  parameter_group_name            = aws_db_parameter_group.pacer.name
  vpc_security_group_ids          = [aws_security_group.db.id]
  publicly_accessible             = false
  multi_az                        = true
  backup_retention_period         = 14
  backup_window                   = "20:30-21:00"         # UTC = 02:00-02:30 IST, outside calling hours
  maintenance_window              = "sun:21:30-sun:22:30" # UTC = Mon 03:00-04:00 IST
  auto_minor_version_upgrade      = true
  copy_tags_to_snapshot           = true
  deletion_protection             = true
  skip_final_snapshot             = false
  final_snapshot_identifier       = "${local.name}-db-final"
  enabled_cloudwatch_logs_exports = ["postgresql"]
}

# In-India DR: automated backups and transaction logs replicate to Hyderabad,
# so a Mumbai regional outage can be restored to a point in time minutes old.
# Recovery is a restore plus a fenced cut-over (REPORT.md, Part D), never two
# regions dialing at once.
resource "aws_kms_key" "dr" {
  provider                = aws.dr
  description             = "${local.name}: replicated RDS backups in ${var.dr_region}"
  enable_key_rotation     = true
  deletion_window_in_days = 30
}

resource "aws_db_instance_automated_backups_replication" "dr" {
  provider               = aws.dr
  source_db_instance_arn = aws_db_instance.pacer.arn
  kms_key_id             = aws_kms_key.dr.arn
  retention_period       = 14
}

# ---------------------------------------------------------------- image + logs
resource "aws_ecr_repository" "pacer" {
  name                 = local.name
  image_tag_mutability = "IMMUTABLE"
  image_scanning_configuration {
    scan_on_push = true
  }
  encryption_configuration {
    encryption_type = "KMS"
    kms_key         = aws_kms_key.pacer.arn
  }
}

resource "aws_cloudwatch_log_group" "pacer" {
  name              = local.log_group
  retention_in_days = 30 # service logs carry ids and counts only; the call audit trail lives in the database
  kms_key_id        = aws_kms_key.pacer.arn
}

# ---------------------------------------------------------------- IAM
data "aws_iam_policy_document" "ecs_tasks_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
}

# Execution role: used by the ECS agent to pull the image, write logs and inject secrets.
resource "aws_iam_role" "execution" {
  name               = "${local.name}-execution"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_assume.json
}

data "aws_iam_policy_document" "execution" {
  statement {
    sid       = "EcrAuth"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"] # this action does not support resource-level permissions
  }
  statement {
    sid       = "EcrPull"
    actions   = ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer", "ecr:BatchCheckLayerAvailability"]
    resources = [aws_ecr_repository.pacer.arn]
  }
  statement {
    sid       = "Logs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.pacer.arn}:*"]
  }
  statement {
    sid       = "InjectSecrets"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [aws_secretsmanager_secret.vendor_api_key.arn, aws_secretsmanager_secret.db_app.arn]
  }
  statement {
    sid       = "DecryptSecretsAndImage"
    actions   = ["kms:Decrypt"]
    resources = [aws_kms_key.pacer.arn]
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["secretsmanager.${var.region}.amazonaws.com", "ecr.${var.region}.amazonaws.com"]
    }
  }
}

resource "aws_iam_role_policy" "execution" {
  name   = "${local.name}-execution"
  role   = aws_iam_role.execution.id
  policy = data.aws_iam_policy_document.execution.json
}

# Task role: what the pacer process itself may call. No wildcard actions.
resource "aws_iam_role" "task" {
  name               = "${local.name}-task"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_assume.json
}

data "aws_iam_policy_document" "task" {
  statement {
    sid = "DialQueue"
    actions = ["sqs:SendMessage", "sqs:ReceiveMessage", "sqs:DeleteMessage",
    "sqs:ChangeMessageVisibility", "sqs:GetQueueAttributes"]
    resources = [aws_sqs_queue.dial_queue.arn]
  }
  statement {
    sid       = "QueueEncryption"
    actions   = ["kms:GenerateDataKey", "kms:Decrypt"]
    resources = [aws_kms_key.pacer.arn]
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["sqs.${var.region}.amazonaws.com"]
    }
  }
  statement {
    sid       = "ScaleInProtectionForOwnTask"
    actions   = ["ecs:UpdateTaskProtection", "ecs:GetTaskProtection"]
    resources = ["arn:${local.partition}:ecs:${var.region}:${local.account_id}:task/${aws_ecs_cluster.voiz.name}/*"]
  }
}

resource "aws_iam_role_policy" "task" {
  name   = "${local.name}-task"
  role   = aws_iam_role.task.id
  policy = data.aws_iam_policy_document.task.json
}

# ---------------------------------------------------------------- ECS
resource "aws_ecs_cluster" "voiz" {
  name = "voiz"
}

resource "aws_ecs_task_definition" "pacer" {
  family                   = local.name
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 256
  memory                   = 512
  task_role_arn            = aws_iam_role.task.arn
  execution_role_arn       = aws_iam_role.execution.arn

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = var.cpu_architecture
  }

  volume {
    name = "tmp" # writable scratch for the heartbeat file; the root filesystem is read-only
  }

  container_definitions = jsonencode([{
    name                   = "pacer"
    image                  = var.image
    essential              = true
    user                   = "10001:10001"
    readonlyRootFilesystem = true
    stopTimeout            = 120 # Fargate maximum; the service drains in DRAIN_TIMEOUT_S (100 s)
    linuxParameters = {
      initProcessEnabled = true
      capabilities       = { drop = ["ALL"] }
    }
    mountPoints = [{ sourceVolume = "tmp", containerPath = "/tmp", readOnly = false }]
    environment = [
      { name = "MAX_CONCURRENCY", value = tostring(var.max_concurrency) },
      { name = "RUN_SCHEDULER", value = "true" },
      { name = "TRUNK_ID", value = var.trunk_id },
      { name = "SQS_QUEUE_URL", value = aws_sqs_queue.dial_queue.url },
      { name = "DRAIN_TIMEOUT_S", value = "100" },
      { name = "LOG_STDOUT", value = "true" },
      { name = "LOG_PATH", value = "" },
      { name = "HEARTBEAT_PATH", value = "/tmp/pacer-heartbeat.json" },
      { name = "METRICS_INTERVAL_S", value = "60" },
    ]
    secrets = [
      { name = "VENDOR_API_KEY", valueFrom = aws_secretsmanager_secret.vendor_api_key.arn },
      { name = "DB_CREDENTIALS", valueFrom = aws_secretsmanager_secret.db_app.arn },
    ]
    healthCheck = {
      command     = ["CMD", "python", "-m", "pacer.health"]
      interval    = 30
      timeout     = 5
      retries     = 3
      startPeriod = 60
    }
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = aws_cloudwatch_log_group.pacer.name
        awslogs-region        = var.region
        awslogs-stream-prefix = "pacer"
        mode                  = "non-blocking" # a slow log API must not stall the event loop mid-call
        max-buffer-size       = "25m"
      }
    }
  }])
}

# Two tasks for availability, not for throughput: throughput is bounded by the
# trunk (40 channels, 30 starts/min), which the database enforces across tasks.
# The CPU target-tracking policy (2-20 tasks) was removed: CPU does not measure
# this I/O-bound workload, and every scale-in killed calls mid-conversation.
# Add trunks to add throughput (see REPORT.md, capacity).
resource "aws_ecs_service" "pacer" {
  name                               = local.name
  cluster                            = aws_ecs_cluster.voiz.id
  task_definition                    = aws_ecs_task_definition.pacer.arn
  desired_count                      = 2
  launch_type                        = "FARGATE"
  platform_version                   = "LATEST"
  deployment_minimum_healthy_percent = 100
  deployment_maximum_percent         = 200
  enable_execute_command             = false
  propagate_tags                     = "SERVICE"

  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }

  network_configuration {
    subnets          = var.private_subnet_ids
    security_groups  = [aws_security_group.app.id]
    assign_public_ip = false
  }
}

# ---------------------------------------------------------------- alarms
# 1. Pacer stalled or starved of channels: the window is open, at least one
#    trunk's worth of borrowers is due, and starts fall below half of the
#    expected 5-minute rate, min(C x 300 / channel_seconds_per_start, the
#    28-per-65 s admission ceiling). At 40 channels that is 88 expected and a
#    page below 44. INC-2411 leaked channels gradually, so "zero dials" would
#    not have paged, and a C/4 floor (10 per 5 min) slept through a day at 24%
#    of normal throughput.
#    1 of 1 so the page lands ~5 min after the first breaching period (2 of 2
#    paged at 10 min plus ingestion, over the 10-minute target).
#    Missing data pages too, because a dead service emits nothing.
#    Replayed in sim/alarm_replay.py (REPORT.md, alarms).
resource "aws_cloudwatch_metric_alarm" "pacer_stalled" {
  alarm_name          = "${local.name}-stalled"
  alarm_description   = "Window open, due backlog >= channels, fewer than half the expected starts in a 5-minute period (pages ~5 min after onset)."
  comparison_operator = "GreaterThanOrEqualToThreshold"
  threshold           = 1
  evaluation_periods  = 1
  datapoints_to_alarm = 1
  treat_missing_data  = "breaching"
  alarm_actions       = [var.alarm_topic_arn]
  ok_actions          = [var.alarm_topic_arn]

  metric_query {
    id          = "stalled"
    expression  = "IF(window > 0 AND backlog >= ${var.max_concurrency} AND dials < ${local.stall_min_starts}, 1, 0)"
    label       = "Stalled"
    return_data = true
  }
  metric_query {
    id = "dials"
    metric {
      namespace   = local.metric_ns
      metric_name = "DialsStarted"
      dimensions  = local.metric_dims
      period      = 300
      stat        = "Sum"
    }
  }
  metric_query {
    id = "backlog"
    metric {
      namespace   = local.metric_ns
      metric_name = "DueBacklog"
      dimensions  = local.metric_dims
      period      = 300
      stat        = "Maximum"
    }
  }
  metric_query {
    id = "window"
    metric {
      namespace   = local.metric_ns
      metric_name = "CallingWindowOpen"
      dimensions  = local.metric_dims
      period      = 300
      stat        = "Maximum"
    }
  }
}

# 2. Customer harm seen in the vendor's CDR ledger (what the lender audits),
#    published by a reconciliation job that is independent of the pacer's own
#    checks: starts outside 08:00-19:00 IST, dials after a PTP, repeat dials
#    within 10 minutes, borrowers over the daily cap. Any non-zero value pages.
resource "aws_cloudwatch_metric_alarm" "cdr_customer_harm" {
  alarm_name          = "${local.name}-cdr-customer-harm"
  alarm_description   = "Vendor CDRs show a compliance breach (window, PTP, duplicate or attempt cap)."
  comparison_operator = "GreaterThanThreshold"
  threshold           = 0
  evaluation_periods  = 1
  # Missing data pages: a harm alarm with no feed must not look green. Until the
  # reconciliation job publishes these metrics, this alarm sits in ALARM by design.
  treat_missing_data = "breaching"
  alarm_actions      = [var.alarm_topic_arn]

  metric_query {
    id          = "harm"
    expression  = "FILL(w,0) + FILL(p,0) + FILL(d,0) + FILL(c,0)"
    label       = "CDR harm events"
    return_data = true
  }
  dynamic "metric_query" {
    for_each = {
      w = "CdrStartsOutsideWindow"
      p = "CdrDialsAfterPtp"
      d = "CdrDuplicateDials10m"
      c = "CdrOverAttemptCap"
    }
    content {
      id = metric_query.key
      metric {
        namespace   = "VOIZ/Compliance"
        metric_name = metric_query.value
        dimensions  = { Trunk = var.trunk_id }
        period      = 300
        stat        = "Sum"
      }
    }
  }
}

# 3. Vendor 429s: admission is meant to keep these at ~0. A burst means another
#    client shares the trunk, the contract limit changed, or admission broke.
#    429s are refunded (no attempt spent), so this protects throughput and the
#    vendor relationship. 50 per 5 min = a third of the 150-start quota rejected;
#    the fixed pacer peaked at 27 in the simulator at 120 channels, the original at 270.
resource "aws_cloudwatch_metric_alarm" "vendor_429" {
  alarm_name          = "${local.name}-vendor-429"
  alarm_description   = "More than 50 vendor 429s in a 5-minute period (a third of the trunk's start quota)."
  namespace           = local.metric_ns
  metric_name         = "Vendor429"
  dimensions          = local.metric_dims
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  datapoints_to_alarm = 1
  threshold           = 50
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [var.alarm_topic_arn]
}

# 4. Unknown call outcomes: dial timeouts plus reaped call leases (tasks killed
#    mid-call). Each one is an attempt whose result we do not know. A timeout
#    surfaces dial_timeout_s (600 s) after the call started; this alarm pages
#    ~5 min after the timeouts appear. The stall alarm covers channel loss.
resource "aws_cloudwatch_metric_alarm" "unknown_outcomes" {
  alarm_name          = "${local.name}-unknown-outcomes"
  alarm_description   = "More than 10 timed-out or reaped calls in a 5-minute period (normal is ~2% of starts, ~2-3)."
  comparison_operator = "GreaterThanThreshold"
  threshold           = 10
  evaluation_periods  = 1
  treat_missing_data  = "notBreaching"
  alarm_actions       = [var.alarm_topic_arn]

  metric_query {
    id          = "unknown"
    expression  = "FILL(t,0) + FILL(r,0)"
    label       = "Unknown outcomes"
    return_data = true
  }
  metric_query {
    id = "t"
    metric {
      namespace   = local.metric_ns
      metric_name = "DialTimeouts"
      dimensions  = local.metric_dims
      period      = 300
      stat        = "Sum"
    }
  }
  metric_query {
    id = "r"
    metric {
      namespace   = local.metric_ns
      metric_name = "ReapedCallLeases"
      dimensions  = local.metric_dims
      period      = 300
      stat        = "Sum"
    }
  }
}

# 5. Dead-letter queue is not empty: a claim notification failed three times.
resource "aws_cloudwatch_metric_alarm" "dlq_not_empty" {
  alarm_name          = "${local.name}-dlq-not-empty"
  namespace           = "AWS/SQS"
  metric_name         = "ApproximateNumberOfMessagesVisible"
  dimensions          = { QueueName = aws_sqs_queue.dial_dlq.name }
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [var.alarm_topic_arn]
}

# ---------------------------------------------------------------- outputs
output "dial_queue_url" { value = aws_sqs_queue.dial_queue.url }
output "dial_dlq_url" { value = aws_sqs_queue.dial_dlq.url }
output "db_endpoint" { value = aws_db_instance.pacer.address }
output "log_group" { value = aws_cloudwatch_log_group.pacer.name }
output "ecr_repository_url" { value = aws_ecr_repository.pacer.repository_url }
