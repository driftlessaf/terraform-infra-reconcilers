/*
Copyright 2026 Chainguard, Inc.
SPDX-License-Identifier: Apache-2.0
*/

package main

import (
	"testing"

	"chainguard.dev/terraform-infra-reconcilers/modules/workqueue/dispatchcontrol"
	"github.com/sethvargo/go-envconfig"
)

func TestDispatchControlEnvironment(t *testing.T) {
	// Copy the actual anonymous entrypoint config without changing package state.
	cfg := *env
	cfg.DispatchControl = dispatchcontrol.Config{}
	if err := envconfig.ProcessWith(t.Context(), &envconfig.Config{
		Target: &cfg,
		Lookuper: envconfig.MapLookuper(map[string]string{
			"WORKQUEUE_DISPATCH_CONTROL_BUCKET": "fixture-controls",
			"WORKQUEUE_DISPATCH_CONTROL_NAME":   "fixture.dispatch",
			"WORKQUEUE_DISPATCH_CONTROL_MODE":   "enforce",
		}),
	}); err != nil {
		t.Fatal(err)
	}
	want := dispatchcontrol.Config{Bucket: "fixture-controls", Name: "fixture.dispatch", Mode: "enforce"}
	if cfg.DispatchControl != want {
		t.Errorf("dispatch control: got = %+v, want = %+v", cfg.DispatchControl, want)
	}
}
