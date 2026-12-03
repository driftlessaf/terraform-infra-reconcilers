/*
Copyright 2026 Chainguard, Inc.
SPDX-License-Identifier: Apache-2.0
*/

// Package dispatchcontrol gates queue passes with the shared GCS runtime-control
// record. It leaves event intake and already admitted passes running.
package dispatchcontrol
