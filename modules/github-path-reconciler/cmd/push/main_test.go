/*
Copyright 2026 Chainguard, Inc.
SPDX-License-Identifier: Apache-2.0
*/

package main

import (
	"bytes"
	"context"
	"encoding/json"
	"log/slog"
	"testing"

	"github.com/chainguard-dev/clog"
	"github.com/chainguard-dev/clog/gcp"
	cloudevents "github.com/cloudevents/sdk-go/v2"
	"github.com/google/go-cmp/cmp"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"

	"chainguard.dev/terraform-infra-reconcilers/modules/github-path-reconciler/internal/patterns"
)

func TestHandlePushEventTrace(t *testing.T) {
	recorder := tracetest.NewSpanRecorder()
	provider := sdktrace.NewTracerProvider(sdktrace.WithSpanProcessor(recorder))
	t.Cleanup(func() {
		if err := provider.Shutdown(context.Background()); err != nil {
			t.Error(err)
		}
	})

	configs, err := patterns.ParseRepoConfigs(`[{"owner":"org","repo":"repo","resync_period_hours":1,"path_patterns":["packages/([^/]+[.]yaml)"]}]`)
	if err != nil {
		t.Fatal(err)
	}
	handler := pushHandler{
		repoMap: map[string]patterns.RepoConfig{"org/repo": configs[0]},
		tracer:  provider.Tracer("test"),
		project: "test-project",
	}

	event := cloudevents.NewEvent()
	event.SetType("dev.chainguard.github.push")
	if err := event.SetData(cloudevents.ApplicationJSON, json.RawMessage(`{
		"body": {
			"ref": "refs/heads/main",
			"after": "0123456789abcdef0123456789abcdef01234567",
			"repository": {"owner":{"login":"org"},"name":"repo","default_branch":"main"},
			"commits": [{"modified":["README.md"]}]
		}
	}`)); err != nil {
		t.Fatal(err)
	}

	var logs bytes.Buffer
	ctx := clog.WithLogger(t.Context(), clog.New(gcp.NewHandlerForWriter(&logs, slog.LevelInfo)))
	if err := handler.handlePushEvent(ctx, event); err != nil {
		t.Fatal(err)
	}
	spans := recorder.Ended()
	if len(spans) != 1 || spans[0].Name() != "github.push" {
		t.Fatalf("want one github.push span, got %v", spans)
	}
	span := spans[0].SpanContext()

	type logEntry struct {
		Message string `json:"message"`
		Trace   string `json:"logging.googleapis.com/trace"`
		SpanID  string `json:"logging.googleapis.com/spanId"`
	}
	decoder := json.NewDecoder(&logs)
	for decoder.More() {
		var entry logEntry
		if err := decoder.Decode(&entry); err != nil {
			t.Fatal(err)
		}
		if entry.Message != "Enqueueing 0 unique keys" {
			continue
		}
		want := logEntry{
			Message: "Enqueueing 0 unique keys",
			Trace:   "projects/test-project/traces/" + span.TraceID().String(),
			SpanID:  span.SpanID().String(),
		}
		if diff := cmp.Diff(want, entry); diff != "" {
			t.Errorf("push log (-want, +got):\n%s", diff)
		}
		return
	}
	t.Error("push log missing")
}
