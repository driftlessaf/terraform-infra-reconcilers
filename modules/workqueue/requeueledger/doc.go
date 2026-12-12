/*
Copyright 2026 Chainguard, Inc.
SPDX-License-Identifier: Apache-2.0
*/

// Package requeueledger bounds how often a dead-lettered workqueue key is
// requeued before it completes.
//
// The count is kept in the queue bucket, in an empty object named Prefix plus
// the key, outside the queued, in-progress and dead-letter prefixes. A requeuer
// spends one unit with Spend before it queues the key, so a requeuer that stops
// between the two has used the unit without queueing anything. A requeuer
// resets the count when it finds the key's dead letter gone, which is when the
// key completed. A key that completes and is dead-lettered again before a
// requeuer looks keeps its count: it gets fewer requeues, never more.
//
// Policy decides whether a dead letter may be requeued. Its zero value allows
// every dead letter.
package requeueledger
