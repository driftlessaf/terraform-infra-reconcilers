/*
Copyright 2026 Chainguard, Inc.
SPDX-License-Identifier: Apache-2.0
*/

package main

import (
	"bytes"
	"context"
	"encoding/json"
	"encoding/json/jsontext"
	jsonv2 "encoding/json/v2"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"strings"
	"sync"
	"testing"

	"chainguard.dev/driftlessaf/reconcilers/githubreconciler"
	"chainguard.dev/driftlessaf/workqueue"
	"chainguard.dev/terraform-infra-reconcilers/modules/github-path-reconciler/internal/patterns"
	"github.com/chainguard-dev/clog"
	"github.com/chainguard-dev/clog/gcp"
	cloudevents "github.com/cloudevents/sdk-go/v2"
	"github.com/google/go-cmp/cmp"
	"go.opentelemetry.io/otel/codes"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
	"go.opentelemetry.io/otel/trace"
	"golang.org/x/oauth2"
	"google.golang.org/grpc"
	"google.golang.org/protobuf/testing/protocmp"
)

type pushEnqueue struct {
	Request *workqueue.ProcessRequest
	Span    trace.SpanContext
}

type recordingWorkqueue struct {
	workqueue.Client
	mu       sync.Mutex
	enqueues []pushEnqueue
	err      error
}

func (q *recordingWorkqueue) Process(ctx context.Context, req *workqueue.ProcessRequest, _ ...grpc.CallOption) (*workqueue.ProcessResponse, error) {
	q.mu.Lock()
	defer q.mu.Unlock()

	q.enqueues = append(q.enqueues, pushEnqueue{Request: req, Span: trace.SpanContextFromContext(ctx)})
	if q.err != nil {
		return nil, q.err
	}
	return &workqueue.ProcessResponse{}, nil
}

func TestHandlePushEventTrace(t *testing.T) {
	const commit = "0123456789abcdef0123456789abcdef01234567"
	tokenErr := errors.New("GitHub token source unavailable")
	queueErr := errors.New("workqueue unavailable")
	for _, tc := range []struct {
		name         string
		after        string
		wantRevision string
		forced       bool
		queueErr     error
		wantErr      error
		wantStatus   sdktrace.Status
	}{
		{name: "valid revision", after: commit, wantRevision: commit},
		{name: "short revision", after: commit[:39]},
		{name: "non-hex revision", after: strings.Repeat("z", 40)},
		{
			name: "cannot obtain GitHub client", after: commit, wantRevision: commit,
			forced: true, wantErr: tokenErr,
			wantStatus: sdktrace.Status{Code: codes.Error, Description: "push processing failed"},
		},
		{
			name: "cannot enqueue", after: commit, wantRevision: commit,
			queueErr: queueErr, wantErr: queueErr,
			wantStatus: sdktrace.Status{Code: codes.Error, Description: "push processing failed"},
		},
	} {
		t.Run(tc.name, func(t *testing.T) {
			recorder := tracetest.NewSpanRecorder()
			provider := sdktrace.NewTracerProvider(sdktrace.WithSpanProcessor(recorder))
			t.Cleanup(func() {
				if err := provider.Shutdown(context.Background()); err != nil {
					t.Error(err)
				}
			})

			configs, err := patterns.ParseRepoConfigs(`[{"owner":"org","repo":"repo","resync_period_hours":1,"path_patterns":["(packages/[^/]+[.]yaml)"]}]`)
			if err != nil {
				t.Fatal(err)
			}
			queue := &recordingWorkqueue{err: tc.queueErr}
			handler := pushHandler{
				wqClient: queue,
				repoMap:  map[string]patterns.RepoConfig{"org/repo": configs[0]},
				clientCache: githubreconciler.NewClientCache(func(context.Context, string, string) (oauth2.TokenSource, error) {
					return nil, tokenErr
				}),
				tracer:  provider.Tracer("test"),
				project: "test-project",
			}

			event := cloudevents.NewEvent()
			event.SetType("dev.chainguard.github.push")
			if err := event.SetData(cloudevents.ApplicationJSON, json.RawMessage(fmt.Sprintf(`{
				"body": {
					"ref": "refs/heads/main",
					"after": %q,
					"forced": %t,
					"repository": {"owner":{"login":"org"},"name":"repo","default_branch":"main"},
					"commits": [{"modified":["packages/foo.yaml"]}]
				}
			}`, tc.after, tc.forced))); err != nil {
				t.Fatal(err)
			}

			var logs bytes.Buffer
			ctx := clog.WithLogger(t.Context(), clog.New(gcp.NewHandlerForWriter(&logs, slog.LevelInfo)))
			if err := handler.handlePushEvent(ctx, event); !errors.Is(err, tc.wantErr) {
				t.Fatalf("handlePushEvent() = %v, want %v", err, tc.wantErr)
			}
			spans := recorder.Ended()
			if len(spans) != 1 {
				t.Fatalf("want one push span, got %d", len(spans))
			}
			span := spans[0]
			type pushSpan struct {
				Name       string
				Attributes map[string]string
				Status     sdktrace.Status
			}
			got := pushSpan{Name: span.Name(), Attributes: make(map[string]string), Status: span.Status()}
			for _, attr := range span.Attributes() {
				got.Attributes[string(attr.Key)] = attr.Value.AsString()
			}
			want := pushSpan{
				Name:       "github.push",
				Attributes: map[string]string{"vcs.owner.name": "org", "vcs.repository.name": "repo"},
				Status:     tc.wantStatus,
			}
			if tc.wantRevision != "" {
				want.Attributes["vcs.ref.head.revision"] = tc.wantRevision
			}
			if diff := cmp.Diff(want, got); diff != "" {
				t.Errorf("push span (-want, +got):\n%s", diff)
			}
			var wantEnqueues []pushEnqueue
			if !tc.forced {
				wantEnqueues = []pushEnqueue{{
					Request: &workqueue.ProcessRequest{Key: "https://github.com/org/repo/blob/main/packages/foo.yaml", Priority: 100},
					Span:    span.SpanContext(),
				}}
			}
			if diff := cmp.Diff(wantEnqueues, queue.enqueues, protocmp.Transform()); diff != "" {
				t.Errorf("push enqueue calls (-want, +got):\n%s", diff)
			}

			if tc.wantErr == nil {
				checkPushEnqueueLog(t, &logs, span.SpanContext())
			}
		})
	}
}

func checkPushEnqueueLog(t *testing.T, logs io.Reader, span trace.SpanContext) {
	t.Helper()

	type logEntry struct {
		Message string `json:"message"`
		Trace   string `json:"logging.googleapis.com/trace"`
		SpanID  string `json:"logging.googleapis.com/spanId"`
	}
	var got []logEntry
	decoder := jsontext.NewDecoder(logs)
	for {
		var entry logEntry
		err := jsonv2.UnmarshalDecode(decoder, &entry)
		if errors.Is(err, io.EOF) {
			break
		}
		if err != nil {
			t.Fatalf("decoding the push logs: %v", err)
		}
		if entry.Message == "Enqueueing 1 unique keys" {
			got = append(got, entry)
		}
	}
	want := []logEntry{{
		Message: "Enqueueing 1 unique keys",
		Trace:   "projects/test-project/traces/" + span.TraceID().String(),
		SpanID:  span.SpanID().String(),
	}}
	if diff := cmp.Diff(want, got); diff != "" {
		t.Errorf("push enqueue logs (-want, +got):\n%s", diff)
	}
}
