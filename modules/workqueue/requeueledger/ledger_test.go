/*
Copyright 2026 Chainguard, Inc.
SPDX-License-Identifier: Apache-2.0
*/

package requeueledger

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"strings"
	"testing"

	"cloud.google.com/go/storage"
	"github.com/fsouza/fake-gcs-server/fakestorage"
	"github.com/google/go-cmp/cmp"
	"google.golang.org/api/googleapi"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"

	"chainguard.dev/driftlessaf/workqueue/gcs"
)

func TestSpend(t *testing.T) {
	l, _ := fixture(t)
	ctx := t.Context()

	got, err := l.Get(ctx, "key")
	if err != nil || got != (Entry{}) {
		t.Fatalf("Get before any spend: got = %+v, %v; want the zero Entry", got, err)
	}

	first, err := l.Spend(ctx, "key", Entry{})
	if err != nil || first.Requeues != 1 || first.Generation == 0 {
		t.Fatalf("first Spend: got = %+v, %v; want 1 requeue at a generation", first, err)
	}
	second, err := l.Spend(ctx, "key", first)
	if err != nil || second.Requeues != 2 || second.Generation == first.Generation {
		t.Fatalf("second Spend: got = %+v, %v; want 2 requeues at a new generation", second, err)
	}

	// Two requeuers that read the same entry cannot both spend it.
	for _, stale := range []Entry{{}, first} {
		if _, err := l.Spend(ctx, "key", stale); !errors.Is(err, ErrChanged) {
			t.Errorf("Spend from stale entry %+v: got = %v, want = %v", stale, err, ErrChanged)
		}
	}

	got, err = l.Get(ctx, "key")
	if err != nil || got != second {
		t.Errorf("Get: got = %+v, %v; want = %+v", got, err, second)
	}
}

func TestReset(t *testing.T) {
	l, _ := fixture(t)
	ctx := t.Context()

	if err := l.Reset(ctx, "key", Entry{}); err != nil {
		t.Errorf("Reset with no ledger object: got = %v, want = nil", err)
	}

	first, err := l.Spend(ctx, "key", Entry{})
	if err != nil {
		t.Fatal(err)
	}
	second, err := l.Spend(ctx, "key", first)
	if err != nil {
		t.Fatal(err)
	}
	// A requeuer that read the entry before another one spent it must not
	// delete the newer count.
	if err := l.Reset(ctx, "key", first); !errors.Is(err, ErrChanged) {
		t.Errorf("Reset from a stale entry: got = %v, want = %v", err, ErrChanged)
	}
	if got, err := l.Get(ctx, "key"); err != nil || got != second {
		t.Errorf("Get after the refused reset: got = %+v, %v; want = %+v", got, err, second)
	}

	if err := l.Reset(ctx, "key", second); err != nil {
		t.Fatalf("Reset: got = %v, want = nil", err)
	}
	if got, err := l.Get(ctx, "key"); err != nil || got != (Entry{}) {
		t.Errorf("Get after the reset: got = %+v, %v; want the zero Entry", got, err)
	}
	if err := l.Reset(ctx, "key", second); err != nil {
		t.Errorf("Reset of an object already gone: got = %v, want = nil", err)
	}
	// The spent entry is gone, so a requeuer still holding it cannot spend it.
	if _, err := l.Spend(ctx, "key", second); !errors.Is(err, ErrChanged) {
		t.Errorf("Spend from an entry that was reset: got = %v, want = %v", err, ErrChanged)
	}
}

func TestList(t *testing.T) {
	l, bucket := fixture(t)
	ctx := t.Context()

	if got, err := l.List(ctx); err != nil || len(got) != 0 {
		t.Fatalf("List of an empty bucket: got = %v, %v; want none", got, err)
	}

	want := map[string]Entry{}
	for key, n := range map[string]int{"a": 1, "nested/key": 3} {
		var entry Entry
		for range n {
			var err error
			if entry, err = l.Spend(ctx, key, entry); err != nil {
				t.Fatal(err)
			}
		}
		want[key] = entry
	}
	// Queue objects are not ledger entries.
	write(t, bucket, "dead-letter/a", map[string]string{"attempts": "5"})

	got, err := l.List(ctx)
	if err != nil {
		t.Fatalf("List: got = %v, want = nil", err)
	}
	if diff := cmp.Diff(want, got); diff != "" {
		t.Errorf("List (-want +got):\n%s", diff)
	}
}

// A count that cannot be read is an error, never zero requeues.
func TestUnreadableCount(t *testing.T) {
	for _, tc := range []struct {
		name     string
		metadata map[string]string
	}{
		{name: "missing"},
		{name: "not a number", metadata: map[string]string{countMetadataKey: "many"}},
		{name: "negative", metadata: map[string]string{countMetadataKey: "-1"}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			l, bucket := fixture(t)
			write(t, bucket, Prefix+"key", tc.metadata)

			if got, err := l.Get(t.Context(), "key"); err == nil {
				t.Errorf("Get: got = %+v, want an error", got)
			}
			if got, err := l.List(t.Context()); err == nil {
				t.Errorf("List: got = %v, want an error", got)
			}
		})
	}
}

func TestSpendKeyTooLong(t *testing.T) {
	l, _ := fixture(t)
	// The longest key the queue's own prefixes leave room for.
	key := strings.Repeat("k", maxObjectName-len("dead-letter/"))
	if _, err := l.Spend(t.Context(), key, Entry{}); !errors.Is(err, ErrKeyTooLong) {
		t.Errorf("Spend: got = %v, want = %v", err, ErrKeyTooLong)
	}
}

// A storage error is reported as one. It is not a count, and not ErrChanged,
// which a caller treats as another requeuer's work.
func TestStorageErrors(t *testing.T) {
	server, err := fakestorage.NewServerWithOptions(fakestorage.Options{Scheme: "http"})
	if err != nil {
		t.Fatal(err)
	}
	server.CreateBucketWithOpts(fakestorage.CreateBucketOpts{Name: "queue"})
	client := server.Client()
	t.Cleanup(func() { _ = client.Close() })
	// Without retries a refused connection fails at once.
	l := New(client.Bucket("queue").Retryer(storage.WithPolicy(storage.RetryNever)))
	seen, err := l.Spend(t.Context(), "key", Entry{})
	if err != nil {
		t.Fatal(err)
	}
	server.Stop()

	check := func(op string, err error) {
		t.Helper()
		if err == nil || errors.Is(err, ErrChanged) {
			t.Errorf("%s with storage down: got = %v, want a storage error", op, err)
		}
	}
	_, err = l.Get(t.Context(), "key")
	check("Get", err)
	_, err = l.List(t.Context())
	check("List", err)
	_, err = l.Spend(t.Context(), "key", seen)
	check("Spend", err)
	check("Reset", l.Reset(t.Context(), "key", seen))
}

func TestPreconditionFailed(t *testing.T) {
	for _, tc := range []struct {
		name string
		err  error
		want bool
	}{
		{name: "HTTP 412", err: &googleapi.Error{Code: http.StatusPreconditionFailed}, want: true},
		{name: "wrapped HTTP 412", err: fmt.Errorf("close: %w", &googleapi.Error{Code: http.StatusPreconditionFailed}), want: true},
		{name: "HTTP 503", err: &googleapi.Error{Code: http.StatusServiceUnavailable}},
		{name: "gRPC failed precondition", err: status.Error(codes.FailedPrecondition, "conditionNotMet"), want: true},
		{name: "gRPC unavailable", err: status.Error(codes.Unavailable, "unavailable")},
		{name: "not found", err: storage.ErrObjectNotExist},
		{name: "canceled", err: context.Canceled},
	} {
		t.Run(tc.name, func(t *testing.T) {
			if got := preconditionFailed(tc.err); got != tc.want {
				t.Errorf("preconditionFailed(%v): got = %v, want = %v", tc.err, got, tc.want)
			}
		})
	}
}

// The queue lists its whole bucket. Ledger objects are not work, and they do
// not carry the attempts metadata its gauge reads.
func TestLedgerObjectsAreNotQueueKeys(t *testing.T) {
	l, bucket := fixture(t)
	entry, err := l.Spend(t.Context(), "key", Entry{})
	if err != nil {
		t.Fatal(err)
	}
	attrs, err := bucket.Object(Prefix + "key").Attrs(t.Context())
	if err != nil {
		t.Fatal(err)
	}
	if diff := cmp.Diff(map[string]string{countMetadataKey: "1"}, attrs.Metadata); diff != "" {
		t.Errorf("ledger object metadata (-want +got):\n%s", diff)
	}
	if attrs.Generation != entry.Generation {
		t.Errorf("generation: got = %d, want = %d", entry.Generation, attrs.Generation)
	}

	wip, queued, dead, err := gcs.NewWorkQueue(bucket, 10).Enumerate(t.Context())
	if err != nil {
		t.Fatalf("Enumerate: got = %v, want = nil", err)
	}
	if len(wip)+len(queued)+len(dead) != 0 {
		t.Errorf("Enumerate: got = %d in progress, %d queued, %d dead-lettered; want none", len(wip), len(queued), len(dead))
	}
}

func fixture(t *testing.T) (*Ledger, *storage.BucketHandle) {
	t.Helper()
	server, err := fakestorage.NewServerWithOptions(fakestorage.Options{Scheme: "http"})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(server.Stop)
	server.CreateBucketWithOpts(fakestorage.CreateBucketOpts{Name: "queue"})
	client := server.Client()
	t.Cleanup(func() { _ = client.Close() })
	bucket := client.Bucket("queue")
	return New(bucket), bucket
}

func write(t *testing.T, bucket *storage.BucketHandle, name string, metadata map[string]string) {
	t.Helper()
	w := bucket.Object(name).NewWriter(t.Context())
	w.Metadata = metadata
	if err := w.Close(); err != nil {
		t.Fatalf("write %q: %v", name, err)
	}
}
