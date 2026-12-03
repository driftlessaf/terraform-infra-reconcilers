/*
Copyright 2026 Chainguard, Inc.
SPDX-License-Identifier: Apache-2.0
*/

package dispatchcontrol

import (
	"context"
	"errors"
	"time"

	"cloud.google.com/go/storage"
	"github.com/chainguard-dev/clog"

	"chainguard.dev/driftlessaf/runtimecontrol"
	"chainguard.dev/driftlessaf/workqueue/dispatcher"
)

// Config is decoded with the WORKQUEUE_DISPATCH_CONTROL_ environment prefix.
// All fields unset preserves existing behavior. Partial settings refuse startup.
type Config struct {
	Bucket string `env:"BUCKET"`
	Name   string `env:"NAME"`
	Mode   string `env:"MODE"`
}

// New constructs the pass gate using the caller-owned GCS client. Shadow logs
// decisions without holding passes; enforce fails closed. It never writes a
// control or work key; enforce journals passes in the existing queue bucket.
// An unconfigured gate needs no client.
func (c Config) New(client *storage.Client, queueBucket string) (dispatcher.PassGate, error) {
	if c == (Config{}) {
		return nil, nil
	}
	if c.Bucket == "" || c.Name == "" || (c.Mode != "shadow" && c.Mode != "enforce") {
		return nil, errors.New("WORKQUEUE_DISPATCH_CONTROL_BUCKET, NAME and MODE (shadow or enforce) must be configured together")
	}
	if client == nil || queueBucket == "" {
		return nil, errors.New("dispatch control requires a GCS client and workqueue bucket")
	}
	return newGate(runtimecontrol.NewReader(client, c.Bucket, c.Name), client.Bucket(queueBucket), c), nil
}

type stateReader interface {
	Read(context.Context) (runtimecontrol.State, error)
}

// readState bounds every uncached read, including the authorization read after
// a durable permit exists. A read that exceeds its deadline never authorizes.
func readState(ctx context.Context, reader stateReader, cfg Config) (runtimecontrol.State, error) {
	readCtx, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()
	state, err := reader.Read(readCtx)
	err = errors.Join(err, readCtx.Err())
	if err != nil {
		clog.ErrorContext(ctx, "Failed to read workqueue dispatch control", "control", cfg.Name, "mode", cfg.Mode, "error", err)
	}
	return state, err
}

// newGate is shared by production construction and storage-backed contract tests.
func newGate(reader stateReader, bucket *storage.BucketHandle, cfg Config) dispatcher.PassGate {
	return func(ctx context.Context) (func(error) error, error) {
		state, err := readState(ctx, reader, cfg)
		clog.InfoContext(ctx, "Workqueue dispatch control evaluated", "control", cfg.Name, "mode", cfg.Mode,
			"generation", state.Generation, "enabled", state.Enabled, "missing", state.Missing)
		// Shadow must not change queue behavior or create operational markers.
		if cfg.Mode == "shadow" {
			return func(error) error { return nil }, nil
		}
		if err != nil {
			return nil, err
		}
		if state.Missing || !state.Enabled {
			return nil, nil
		}

		// A preflight avoids marker writes for held passes. Only the second read,
		// after marker creation, authorizes queue access. A pass absent from a
		// post-hold marker inventory therefore cannot use a pre-hold enabled read.
		permit, err := createPermit(ctx, bucket, cfg.Name)
		if err != nil {
			return nil, err
		}
		state, err = readState(ctx, reader, cfg)
		if err != nil || state.Missing || !state.Enabled {
			return nil, errors.Join(err, permit.finish(nil))
		}
		clog.InfoContext(ctx, "Workqueue dispatch pass admitted", "control", cfg.Name, "generation", state.Generation, "dispatch_pass", permit.id)
		return permit.finish, nil
	}
}
