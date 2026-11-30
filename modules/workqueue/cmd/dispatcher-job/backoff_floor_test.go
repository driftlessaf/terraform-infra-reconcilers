/*
Copyright 2026 Chainguard, Inc.
SPDX-License-Identifier: Apache-2.0
*/

package main

import (
	"context"
	"errors"
	"os"
	"strings"
	"testing"
	"time"

	"chainguard.dev/driftlessaf/workqueue"
	"chainguard.dev/driftlessaf/workqueue/dispatcher"
	"chainguard.dev/driftlessaf/workqueue/inmem"
	"github.com/sethvargo/go-envconfig"
)

// backoffFloorVariable is the name the module's Terraform sets. The test
// names it apart from the struct tag, so a tag that reads another name fails.
const backoffFloorVariable = "WORKQUEUE_BACKOFF_FLOOR"

// TestBackoffFloor reads the environment as main does, builds the
// dispatcher's options from it, fails a key once and enqueues it again
// during the failure's backoff, as a resync or a new event does. With the
// variable unset or false the enqueue is new input: the wait ends and the
// attempts start again. With it true the key keeps both, whatever its shape.
func TestBackoffFloor(t *testing.T) {
	for _, tc := range []struct {
		name         string
		value        string
		wantAttempts int32
		wantWaiting  bool
	}{
		{name: "unset", value: "", wantAttempts: 0, wantWaiting: false},
		{name: "false", value: "false", wantAttempts: 0, wantWaiting: false},
		{name: "true", value: "true", wantAttempts: 1, wantWaiting: true},
	} {
		for _, key := range []string{"some-key", "a/key/with/segments"} {
			t.Run(tc.name+"/"+key, func(t *testing.T) {
				for name, value := range map[string]string{
					"WORKQUEUE_CONCURRENCY": "1",
					"WORKQUEUE_BATCH_SIZE":  "1",
					"WORKQUEUE_MODE":        "gcs",
					"WORKQUEUE_TARGET":      "http://localhost:8081",
				} {
					t.Setenv(name, value)
				}
				t.Setenv(backoffFloorVariable, tc.value)
				if tc.value == "" {
					if err := os.Unsetenv(backoffFloorVariable); err != nil {
						t.Fatalf("Unsetenv: %v", err)
					}
				}
				var cfg envConfig
				if err := envconfig.Process(t.Context(), &cfg); err != nil {
					t.Fatalf("reading the environment: %v", err)
				}
				opts := dispatcherOptions(t.Context(), &cfg)

				queue := inmem.NewWorkQueue(1)
				if err := queue.Queue(t.Context(), key, workqueue.Options{}); err != nil {
					t.Fatalf("Queue: %v", err)
				}
				fail := func(context.Context, string, workqueue.Options) error { return errors.New("failed") }
				if err := dispatcher.HandleAsync(t.Context(), queue, 1, 1, fail, 3, opts...)(); err != nil {
					t.Fatalf("the pass: %v", err)
				}
				failed, err := queue.Get(t.Context(), key)
				if err != nil {
					t.Fatalf("Get after the failure: %v", err)
				}
				if failed.GetAttempts() != 1 || !time.Unix(failed.GetNotBeforeTime(), 0).After(time.Now()) {
					t.Fatalf("after the failure: got attempts = %d, not-before = %s; want one attempt and a wait",
						failed.GetAttempts(), time.Unix(failed.GetNotBeforeTime(), 0))
				}

				if err := queue.Queue(t.Context(), key, workqueue.Options{}); err != nil {
					t.Fatalf("Queue during the wait: %v", err)
				}
				got, err := queue.Get(t.Context(), key)
				if err != nil {
					t.Fatalf("Get after the enqueue: %v", err)
				}
				if got.GetAttempts() != tc.wantAttempts {
					t.Errorf("attempts after the enqueue: got = %d, want %d", got.GetAttempts(), tc.wantAttempts)
				}
				if waiting := got.GetNotBeforeTime() == failed.GetNotBeforeTime(); waiting != tc.wantWaiting {
					t.Errorf("the failure's wait is kept: got = %t, want %t", waiting, tc.wantWaiting)
				}
			})
		}
	}
}

// TestTerraformSetsTheBackoffFloorVariable reads the Terraform that builds
// this dispatcher's environment: it sets the variable TestBackoffFloor sets,
// to the value the dispatcher reads as on.
func TestTerraformSetsTheBackoffFloorVariable(t *testing.T) {
	const file = "../../../regional-go-reconciler/reconciler-job.tf"
	terraform, err := os.ReadFile(file)
	if err != nil {
		t.Fatalf("reading %s: %v", file, err)
	}
	want := `{ name = "` + backoffFloorVariable + `", value = "true" }`
	if !strings.Contains(string(terraform), want) {
		t.Errorf("%s does not set the variable the dispatcher reads: want it to contain %s", file, want)
	}
}
