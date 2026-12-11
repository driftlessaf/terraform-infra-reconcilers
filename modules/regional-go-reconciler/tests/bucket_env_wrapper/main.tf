// Copyright 2026 Chainguard, Inc.
// SPDX-License-Identifier: Apache-2.0

// Test fixture: a short-mode caller whose container environment reads the
// module's own bucket output, as bots/mcp-slack-bot/iac does. The plan fails
// with a dependency cycle if the bucket depends on the Cloud Run service.

terraform {
  required_version = ">= 1.9"

  required_providers {
    ko     = { source = "ko-build/ko" }
    cosign = { source = "chainguard-dev/cosign" }
    google = {
      source  = "hashicorp/google"
      version = ">= 8.7.0"
    }
    google-beta = {
      source  = "hashicorp/google-beta"
      version = ">= 8.7.0"
    }
    random = { source = "hashicorp/random" }
  }
}

variable "project_id" {
  type = string
}

variable "name" {
  type = string
}

variable "regions" {
  type = any
}

variable "service_account" {
  type = string
}

variable "team" {
  type = string
}

variable "notification_channels" {
  type = list(string)
}

module "reconciler" {
  source = "../.."

  project_id            = var.project_id
  name                  = var.name
  mode                  = "short"
  regions               = var.regions
  service_account       = var.service_account
  team                  = var.team
  notification_channels = var.notification_channels

  containers = {
    "main" = {
      source = {
        working_dir = "."
        importpath  = "example.com/fixture/cmd/app"
      }
      ports = [{ container_port = 8080 }]
      env = [{
        name  = "WORKQUEUE_BUCKET"
        value = module.reconciler.bucket
      }]
    }
  }
}

output "bucket" {
  value = module.reconciler.bucket
}
