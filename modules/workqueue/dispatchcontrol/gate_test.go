/*
Copyright 2026 Chainguard, Inc.
SPDX-License-Identifier: Apache-2.0
*/

package dispatchcontrol

import (
	"context"
	"errors"
	"io"
	"net/http"
	"strings"
	"sync/atomic"
	"testing"

	"chainguard.dev/driftlessaf/workqueue"
	"chainguard.dev/driftlessaf/workqueue/dispatcher"
	"cloud.google.com/go/storage"
	"google.golang.org/api/iterator"
	"google.golang.org/api/option"

	"chainguard.dev/driftlessaf/runtimecontrol"
	"chainguard.dev/driftlessaf/workqueue/gcs"
	"github.com/fsouza/fake-gcs-server/fakestorage"
)

func TestConfigRejectsPartialSettings(t *testing.T) {
	for _, cfg := range []Config{{Bucket: "b"}, {Name: "n"}, {Mode: "enforce"}, {Bucket: "b", Name: "n", Mode: "bad"}} {
		if _, err := cfg.New(nil, "queue"); err == nil {
			t.Errorf("accepted partial config %+v", cfg)
		}
	}
	if gate, err := (Config{}).New(nil, "queue"); err != nil || gate != nil {
		t.Fatalf("unset config enabled=%v, error=%v", gate != nil, err)
	}
}

func TestSharedRecordContract(t *testing.T) {
	for _, tc := range []struct {
		name, body       string
		enabled, wantErr bool
	}{
		{name: "missing"},
		{name: "off", body: `{"schema":1,"control":"materializer.dispatch","enabled":false,"reason":"held"}`},
		{name: "on", enabled: true},
		{name: "malformed", body: `{bad`, wantErr: true},
		{name: "wrong control", body: `{"schema":1,"control":"other","enabled":true,"reason":"wrong"}`, wantErr: true},
		{name: "unknown schema", body: `{"schema":2,"control":"materializer.dispatch","enabled":true,"reason":"wrong"}`, wantErr: true},
		{name: "oversized", body: strings.Repeat("x", 4097), wantErr: true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			_, client := storageFixture(t)
			writer := runtimecontrol.NewWriter(client, "controls", "materializer.dispatch")
			if tc.enabled {
				if _, err := writer.Write(t.Context(), runtimecontrol.Record{Enabled: true, Reason: "enabled"}, 0); err != nil {
					t.Fatal(err)
				}
			}
			if tc.body != "" {
				w := client.Bucket("controls").Object("materializer.dispatch.json").NewWriter(t.Context())
				if _, err := w.Write([]byte(tc.body)); err != nil {
					t.Fatal(err)
				}
				if err := w.Close(); err != nil {
					t.Fatal(err)
				}
			}
			for _, mode := range []string{"shadow", "enforce"} {
				gate, err := (Config{Bucket: "controls", Name: "materializer.dispatch", Mode: mode}).New(client, "queue")
				if err != nil {
					t.Fatal(err)
				}
				done, err := gate(t.Context())
				wantAllowed := mode == "shadow" || tc.enabled
				if (done != nil) != wantAllowed || (err != nil) != (mode == "enforce" && tc.wantErr) {
					t.Errorf("%s: permitted=%v error=%v", mode, done != nil, err)
				}
				if done != nil {
					if err := done(nil); err != nil {
						t.Fatal(err)
					}
				}
			}
		})
	}
}

type failedReader struct{}

func (failedReader) Read(context.Context) (runtimecontrol.State, error) {
	return runtimecontrol.State{Enabled: true}, errors.New("permission denied")
}

func TestReadFailureNeverUsesState(t *testing.T) {
	done, err := newGate(failedReader{}, nil, Config{Name: "materializer.dispatch", Mode: "enforce"})(t.Context())
	if done != nil || err == nil {
		t.Fatalf("read error admitted a pass: %v", err)
	}
}

func TestGateReadsEveryPass(t *testing.T) {
	_, client := storageFixture(t)
	writer := runtimecontrol.NewWriter(client, "controls", "materializer.dispatch")
	state, err := writer.Write(t.Context(), runtimecontrol.Record{Enabled: true, Reason: "enabled"}, 0)
	if err != nil {
		t.Fatal(err)
	}
	gate, err := (Config{Bucket: "controls", Name: "materializer.dispatch", Mode: "enforce"}).New(client, "queue")
	if err != nil {
		t.Fatal(err)
	}
	done, err := gate(t.Context())
	if err != nil || done == nil {
		t.Fatalf("enabled pass refused: %v", err)
	}
	if _, err := writer.Write(t.Context(), runtimecontrol.Record{Enabled: false, Reason: "held"}, state.Generation); err != nil {
		t.Fatal(err)
	}
	next, err := gate(t.Context())
	if err != nil || next != nil {
		t.Fatalf("cached enabled state: %v", err)
	}
	if err := done(nil); err != nil {
		t.Fatal(err)
	} // Existing admission can finish.
}

var _ stateReader = (*failedReader)(nil)
var _ stateReader = (*runtimecontrol.Reader)(nil)

// delayedReader delegates to the real GCS reader and only delays delivery of
// its actual result. A goroutine can be descheduled at that same boundary.
type delayedReader struct {
	reader   *runtimecontrol.Reader
	calls    atomic.Int32
	pause    int32
	observed chan struct{}
	release  chan struct{}
}

func (r *delayedReader) Read(ctx context.Context) (runtimecontrol.State, error) {
	state, err := r.reader.Read(ctx)
	if r.calls.Add(1) == r.pause {
		close(r.observed)
		select {
		case <-r.release:
		case <-ctx.Done():
			return runtimecontrol.State{}, ctx.Err()
		}
	}
	return state, err
}

func passMarkers(t *testing.T, client *storage.Client) map[string]int64 {
	t.Helper()
	found := map[string]int64{}
	objects := client.Bucket("queue").Objects(t.Context(), &storage.Query{Prefix: gcs.DispatchPassPrefix})
	for {
		attrs, err := objects.Next()
		if errors.Is(err, iterator.Done) {
			break
		}
		if err != nil {
			t.Fatal(err)
		}
		found[attrs.Name] = attrs.Generation
	}
	return found
}

func TestHoldCapturesDelayedAdmission(t *testing.T) {
	for _, pause := range []int32{1, 2} {
		t.Run(string('0'+pause), func(t *testing.T) {
			_, client := storageFixture(t)
			writer := runtimecontrol.NewWriter(client, "controls", "materializer.dispatch")
			state, err := writer.Write(t.Context(), runtimecontrol.Record{Enabled: true, Reason: "enabled"}, 0)
			if err != nil {
				t.Fatal(err)
			}
			reader := &delayedReader{reader: runtimecontrol.NewReader(client, "controls", "materializer.dispatch"), pause: pause, observed: make(chan struct{}), release: make(chan struct{})}
			gate := newGate(reader, client.Bucket("queue"), Config{Name: "materializer.dispatch", Mode: "enforce"})
			type result struct {
				done func(error) error
				err  error
			}
			resultCh := make(chan result, 1)
			go func() { done, err := gate(t.Context()); resultCh <- result{done, err} }()
			<-reader.observed
			if _, err := writer.Write(t.Context(), runtimecontrol.Record{Enabled: false, Reason: "held"}, state.Generation); err != nil {
				t.Fatal(err)
			}
			captured := passMarkers(t, client)
			if len(captured) != int(pause-1) {
				t.Fatalf("captured %d markers before releasing read %d", len(captured), pause)
			}
			close(reader.release)
			got := <-resultCh
			if got.err != nil {
				t.Fatal(got.err)
			}
			if pause == 1 {
				if got.done != nil {
					t.Fatal("uncaptured stale preflight authorized queue work")
				}
			} else {
				if got.done == nil {
					t.Fatal("admitted pass: got nil, want the captured old-generation pass")
				}
				if len(passMarkers(t, client)) != 1 {
					t.Fatal("admitted pass lost its durable marker")
				}
				if err := got.done(nil); err != nil {
					t.Fatal(err)
				}
			}
			if len(passMarkers(t, client)) != 0 {
				t.Fatal("settled/held pass left an active marker")
			}
		})
	}
}

func TestFailedPassRetainsPermit(t *testing.T) {
	_, client := storageFixture(t)
	p, err := createPermit(t.Context(), client.Bucket("queue"), "materializer.dispatch")
	if err != nil {
		t.Fatal(err)
	}
	outcome := errors.New("uncertain queue write")
	if err := p.finish(outcome); !errors.Is(err, outcome) {
		t.Fatalf("failure outcome lost: %v", err)
	}
	if len(passMarkers(t, client)) != 1 {
		t.Fatal("failed pass marker disappeared")
	}
	// Even a later explicit cleanup cannot delete a different generation.
	w := p.object.NewWriter(t.Context())
	if _, err := w.Write([]byte("replacement evidence")); err != nil {
		t.Fatal(err)
	}
	if err := w.Close(); err != nil {
		t.Fatal(err)
	}
	if err := p.finish(nil); err == nil {
		t.Fatal("cleanup ignored generation change")
	}
	if len(passMarkers(t, client)) != 1 {
		t.Fatal("new evidence generation disappeared")
	}
}

type failedDeleteTransport struct {
	base   http.RoundTripper
	prefix string
	calls  atomic.Int32
}

func (t *failedDeleteTransport) RoundTrip(request *http.Request) (*http.Response, error) {
	if request.Method == http.MethodDelete && strings.Contains(request.URL.Path, t.prefix) {
		t.calls.Add(1)
		return &http.Response{StatusCode: http.StatusForbidden, Header: http.Header{"Content-Type": []string{"application/json"}}, Body: io.NopCloser(strings.NewReader(`{"error":{"code":403,"message":"injected delete denial"}}`)), Request: request}, nil
	}
	return t.base.RoundTrip(request)
}

var _ http.RoundTripper = (*failedDeleteTransport)(nil)

func TestBestEffortGCSErrorsRetainPermit(t *testing.T) {
	for _, tc := range []struct{ prefix, mode string }{
		{"queued/", "enforce"}, {"dead-letter/", "enforce"}, {"queued/", "shadow"}, {"dead-letter/", "shadow"},
	} {
		prefix, mode := tc.prefix, tc.mode
		t.Run(prefix+mode, func(t *testing.T) {
			server, controlClient := storageFixture(t)
			if _, err := runtimecontrol.NewWriter(controlClient, "controls", "materializer.dispatch").Write(t.Context(), runtimecontrol.Record{Enabled: true, Reason: "local test"}, 0); err != nil {
				t.Fatal(err)
			}
			httpClient := server.HTTPClient()
			faults := &failedDeleteTransport{base: httpClient.Transport, prefix: prefix}
			httpClient.Transport = faults
			queueClient, err := storage.NewClient(t.Context(), option.WithHTTPClient(httpClient), option.WithEndpoint(server.URL()+"/storage/v1/"), option.WithoutAuthentication())
			if err != nil {
				t.Fatal(err)
			}
			defer queueClient.Close()
			q := gcs.NewWorkQueue(queueClient.Bucket("queue"), 10)
			if err := q.Queue(t.Context(), "test-key", workqueue.Options{}); err != nil {
				t.Fatal(err)
			}
			gate, err := (Config{Bucket: "controls", Name: "materializer.dispatch", Mode: mode}).New(controlClient, "queue")
			if err != nil {
				t.Fatal(err)
			}
			callback := func(context.Context, string, workqueue.Options) error { return nil }
			if err := dispatcher.HandleAsync(t.Context(), q, 1, 1, callback, 5, dispatcher.WithPassGate(gate))(); (err != nil) != (mode == "enforce") {
				t.Fatalf("%s pass outcome = %v", mode, err)
			}
			if faults.calls.Load() == 0 {
				t.Fatal("fault injection never reached production delete")
			}
			wantMarkers := 0
			if mode == "enforce" {
				wantMarkers = 1
			}
			if len(passMarkers(t, controlClient)) != wantMarkers {
				t.Fatalf("%s marker behavior changed", mode)
			}
		})
	}
}

func storageFixture(t *testing.T) (*fakestorage.Server, *storage.Client) {
	t.Helper()
	server, err := fakestorage.NewServerWithOptions(fakestorage.Options{Scheme: "http"})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(server.Stop)
	for _, name := range []string{"controls", "queue"} {
		server.CreateBucketWithOpts(fakestorage.CreateBucketOpts{Name: name})
	}
	client := server.Client()
	t.Cleanup(func() { _ = client.Close() })
	return server, client
}
