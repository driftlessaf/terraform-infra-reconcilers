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
	"strconv"
	"strings"

	"cloud.google.com/go/storage"
	"google.golang.org/api/googleapi"
	"google.golang.org/api/iterator"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
)

// Prefix is where ledger objects live in the queue bucket.
const Prefix = "requeue-ledger/"

// countMetadataKey is not "attempts": the queue reads that key from every
// object outside dead-letter/ for its attempts gauge.
const countMetadataKey = "requeues"

// maxObjectName is the longest object name the bucket accepts, in bytes.
const maxObjectName = 1024

var (
	// ErrChanged reports that the ledger object is not the one the caller read.
	// Another requeuer spent or reset it; the caller must not queue the key.
	ErrChanged = errors.New("requeue ledger changed since it was read")

	// ErrKeyTooLong reports a key whose ledger object name would not fit. Such a
	// key has no budget and must not be requeued under one.
	ErrKeyTooLong = errors.New("key is too long for a requeue ledger object")
)

// Entry is a key's ledger as last read. The zero Entry is a key with no ledger
// object: nothing spent.
type Entry struct {
	// Requeues is how many requeues the key has spent since its last Reset.
	Requeues int
	// Generation pins the object the count was read from.
	Generation int64
}

// Ledger reads and writes requeue counts in one queue bucket.
type Ledger struct {
	bucket *storage.BucketHandle
}

// New returns the ledger kept in bucket, the bucket that holds the queue.
func New(bucket *storage.BucketHandle) *Ledger {
	return &Ledger{bucket: bucket}
}

// Get reads the entry for key. A key with no ledger object has the zero Entry.
func (l *Ledger) Get(ctx context.Context, key string) (Entry, error) {
	attrs, err := l.bucket.Object(Prefix + key).Attrs(ctx)
	if errors.Is(err, storage.ErrObjectNotExist) {
		return Entry{}, nil
	}
	if err != nil {
		return Entry{}, fmt.Errorf("read requeue ledger for %q: %w", key, err)
	}
	return entryOf(attrs)
}

// List reads every entry, by key. One unreadable count fails the whole listing:
// a count that cannot be read must not be taken for zero.
func (l *Ledger) List(ctx context.Context) (map[string]Entry, error) {
	q := &storage.Query{Prefix: Prefix}
	if err := q.SetAttrSelection([]string{"Name", "Generation", "Metadata"}); err != nil {
		return nil, fmt.Errorf("SetAttrSelection() = %w", err)
	}
	entries := map[string]Entry{}
	iter := l.bucket.Objects(ctx, q)
	for {
		attrs, err := iter.Next()
		if errors.Is(err, iterator.Done) {
			return entries, nil
		}
		if err != nil {
			return nil, fmt.Errorf("list requeue ledger: %w", err)
		}
		entry, err := entryOf(attrs)
		if err != nil {
			return nil, err
		}
		entries[strings.TrimPrefix(attrs.Name, Prefix)] = entry
	}
}

// Spend records one more requeue of key and returns the new entry. seen is the
// entry the caller decided on. The write holds only if the ledger object is
// still that one, and otherwise fails with ErrChanged. Call it before queueing
// the key, and queue the key only when it returns nil.
//
// A write that landed but whose response was lost can also end as ErrChanged.
// The unit is then spent and the key is not queued.
func (l *Ledger) Spend(ctx context.Context, key string, seen Entry) (Entry, error) {
	name := Prefix + key
	if len(name) > maxObjectName {
		return Entry{}, fmt.Errorf("%w: %q", ErrKeyTooLong, key)
	}
	conds := storage.Conditions{DoesNotExist: true}
	if seen.Generation != 0 {
		conds = storage.Conditions{GenerationMatch: seen.Generation}
	}
	next := seen.Requeues + 1
	w := l.bucket.Object(name).If(conds).NewWriter(ctx)
	// The object is empty; the minimum keeps the buffer the client retries from.
	w.ChunkSize = googleapi.MinUploadChunkSize
	w.Metadata = map[string]string{countMetadataKey: strconv.Itoa(next)}
	if _, err := w.Write(nil); err != nil {
		_ = w.Close()
		return Entry{}, fmt.Errorf("write requeue ledger for %q: %w", key, err)
	}
	if err := w.Close(); err != nil {
		if preconditionFailed(err) {
			return Entry{}, fmt.Errorf("%w: %q", ErrChanged, key)
		}
		return Entry{}, fmt.Errorf("write requeue ledger for %q: %w", key, err)
	}
	return Entry{Requeues: next, Generation: w.Attrs().Generation}, nil
}

// Reset deletes the ledger object for key if it is still the one seen. Call it
// once the key's dead letter is gone. An object that is already gone is a
// reset; one that changed fails with ErrChanged and is left alone.
func (l *Ledger) Reset(ctx context.Context, key string, seen Entry) error {
	if seen.Generation == 0 {
		return nil
	}
	obj := l.bucket.Object(Prefix + key)
	// The delete names the generation as well as requiring it, so it can only
	// ever remove the object that was seen.
	err := obj.Generation(seen.Generation).If(storage.Conditions{GenerationMatch: seen.Generation}).Delete(ctx)
	switch {
	case err == nil:
		return nil
	case preconditionFailed(err):
		return fmt.Errorf("%w: %q", ErrChanged, key)
	case !errors.Is(err, storage.ErrObjectNotExist):
		return fmt.Errorf("reset requeue ledger for %q: %w", key, err)
	}
	// That generation is gone: the object was deleted, or replaced by a spend.
	switch _, err := obj.Attrs(ctx); {
	case errors.Is(err, storage.ErrObjectNotExist):
		return nil
	case err != nil:
		return fmt.Errorf("reset requeue ledger for %q: %w", key, err)
	default:
		return fmt.Errorf("%w: %q", ErrChanged, key)
	}
}

func entryOf(attrs *storage.ObjectAttrs) (Entry, error) {
	count := attrs.Metadata[countMetadataKey]
	n, err := strconv.Atoi(count)
	if err != nil || n < 0 {
		return Entry{}, fmt.Errorf("requeue ledger object %q: invalid %s %q", attrs.Name, countMetadataKey, count)
	}
	return Entry{Requeues: n, Generation: attrs.Generation}, nil
}

func preconditionFailed(err error) bool {
	if gerr, ok := errors.AsType[*googleapi.Error](err); ok {
		return gerr.Code == http.StatusPreconditionFailed
	}
	return status.Code(err) == codes.FailedPrecondition
}
