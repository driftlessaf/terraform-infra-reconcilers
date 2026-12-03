/*
Copyright 2026 Chainguard, Inc.
SPDX-License-Identifier: Apache-2.0
*/

package dispatchcontrol

import (
	"context"
	"crypto/rand"
	"encoding/json"
	"fmt"
	"os"
	"time"

	"chainguard.dev/driftlessaf/workqueue/gcs"
	"cloud.google.com/go/storage"
	"github.com/chainguard-dev/clog"
)

type permit struct {
	ctx         context.Context
	object      *storage.ObjectHandle
	generation  int64
	id, control string
}

func createPermit(ctx context.Context, bucket *storage.BucketHandle, control string) (*permit, error) {
	id := rand.Text()
	object := bucket.Object(gcs.DispatchPassPrefix + id)
	writeCtx, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()
	writer := object.If(storage.Conditions{DoesNotExist: true}).NewWriter(writeCtx)
	writer.ChunkSize = 256 * 1024 // Small markers retain resumable-upload retries.
	writer.ContentType = "application/json"
	body := struct {
		Control   string `json:"control"`
		Execution string `json:"execution,omitempty"`
		Revision  string `json:"revision,omitempty"`
		Service   string `json:"service,omitempty"`
		Job       string `json:"job,omitempty"`
	}{control, os.Getenv("CLOUD_RUN_EXECUTION"), os.Getenv("K_REVISION"), os.Getenv("K_SERVICE"), os.Getenv("CLOUD_RUN_JOB")}
	if err := json.NewEncoder(writer).Encode(body); err != nil {
		_ = writer.Close()
		return nil, fmt.Errorf("write dispatch permit %q: %w", id, err)
	}
	if err := writer.Close(); err != nil {
		return nil, fmt.Errorf("commit dispatch permit %q: %w", id, err)
	}
	return &permit{ctx: ctx, object: object, generation: writer.Attrs().Generation, id: id, control: control}, nil
}

// finish preserves a permit when the queue outcome is uncertain. On success it
// deletes only this generation, after every queue transition has settled.
func (p *permit) finish(outcome error) error {
	if outcome != nil {
		clog.ErrorContext(p.ctx, "Workqueue dispatch pass failed; permit retained", "control", p.control, "dispatch_pass", p.id, "error", outcome)
		return outcome
	}
	cleanupCtx, cancel := context.WithTimeout(context.WithoutCancel(p.ctx), 10*time.Second)
	defer cancel()
	if err := p.object.Generation(p.generation).If(storage.Conditions{GenerationMatch: p.generation}).Delete(cleanupCtx); err != nil {
		return fmt.Errorf("settle dispatch permit %q: %w", p.id, err)
	}
	clog.InfoContext(p.ctx, "Workqueue dispatch pass completed", "control", p.control, "dispatch_pass", p.id)
	return nil
}
