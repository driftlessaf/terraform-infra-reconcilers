/*
Copyright 2026 Chainguard, Inc.
SPDX-License-Identifier: Apache-2.0
*/

package enqueue

import (
	"context"
	"errors"
	"fmt"
	"math"
	"time"

	"golang.org/x/sync/errgroup"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"

	"chainguard.dev/driftlessaf/workqueue"
)

const (
	// maxEnqueueItems caps a batch, as the API documents.
	maxEnqueueItems = 100
	// maxListPageSize caps a ListKeys page, as the API documents.
	maxListPageSize = 1000
	// batchConcurrency is how many keys of one batch reach storage at once.
	batchConcurrency = 10
	// maxDelaySeconds is the longest delay a time.Duration holds.
	maxDelaySeconds = int64(math.MaxInt64 / time.Second)
)

// QueueServer serves the QueueService of one queue from its backend.
type QueueServer struct {
	workqueue.UnimplementedQueueServiceServer

	name string
	wq   workqueue.QueueServiceBackend
}

// RegisterQueueService registers wq's QueueService on s under the queue's
// name. With no name it registers nothing, for receivers deployed without
// one, and it fails when wq can't serve QueueService.
func RegisterQueueService(s grpc.ServiceRegistrar, name string, wq workqueue.Interface) error {
	if name == "" {
		return nil
	}
	backend, ok := wq.(workqueue.QueueServiceBackend)
	if !ok {
		return fmt.Errorf("%T can't serve QueueService", wq)
	}
	workqueue.RegisterQueueServiceServer(s, NewQueueServer(name, backend))
	return nil
}

// NewQueueServer returns a QueueServer for the queue called name, stored in wq.
func NewQueueServer(name string, wq workqueue.QueueServiceBackend) *QueueServer {
	return &QueueServer{name: name, wq: wq}
}

// Enqueue implements workqueue.QueueServiceServer.
func (s *QueueServer) Enqueue(ctx context.Context, req *workqueue.EnqueueRequest) (*workqueue.EnqueueResponse, error) {
	if err := s.checkQueue(req.GetQueue()); err != nil {
		return nil, err
	}
	items := req.GetItems()
	if len(items) > maxEnqueueItems {
		return nil, status.Errorf(codes.InvalidArgument, "%d items, more than the %d a call takes", len(items), maxEnqueueItems)
	}
	now := time.Now()
	opts := make([]workqueue.Options, len(items))
	for i, item := range items {
		o, err := itemOptions(item, now)
		if err != nil {
			return nil, err
		}
		opts[i] = o
	}

	results := make([]workqueue.EnqueueResponse_Result, len(items))
	g, gctx := errgroup.WithContext(ctx)
	g.SetLimit(batchConcurrency)
	for i, item := range items {
		g.Go(func() error {
			result, err := s.wq.Enqueue(gctx, item.GetKey(), opts[i])
			if err != nil {
				return fmt.Errorf("enqueuing %q: %w", item.GetKey(), err)
			}
			results[i] = result
			return nil
		})
	}
	if err := g.Wait(); err != nil {
		return nil, toStatus(err)
	}
	return &workqueue.EnqueueResponse{Results: results}, nil
}

// itemOptions returns the options item enqueues with, given the time now.
func itemOptions(item *workqueue.EnqueueItem, now time.Time) (workqueue.Options, error) {
	if item.GetKey() == "" {
		return workqueue.Options{}, status.Error(codes.InvalidArgument, "an item has no key")
	}
	opts := workqueue.Options{
		Priority:       item.GetPriority(),
		NotBeforeFloor: item.GetNotBeforeFloor(),
	}
	switch when := item.GetWhen().(type) {
	case *workqueue.EnqueueItem_DelaySeconds:
		if when.DelaySeconds < 0 || when.DelaySeconds > maxDelaySeconds {
			return workqueue.Options{}, status.Errorf(codes.InvalidArgument, "key %q has a delay of %d seconds, outside 0 to %d", item.GetKey(), when.DelaySeconds, maxDelaySeconds)
		}
		if when.DelaySeconds > 0 {
			opts.NotBefore = now.Add(time.Duration(when.DelaySeconds) * time.Second)
		}
	case *workqueue.EnqueueItem_NotBefore:
		if err := when.NotBefore.CheckValid(); err != nil {
			return workqueue.Options{}, status.Errorf(codes.InvalidArgument, "key %q has an invalid not_before: %v", item.GetKey(), err)
		}
		opts.NotBefore = when.NotBefore.AsTime()
	}
	// A floor can't be pulled earlier, so one far in the future would park
	// the key for every other producer. Clamp it as the dispatcher clamps a
	// floored requeue.
	if limit := now.Add(workqueue.MaximumRequeueFloor); opts.NotBeforeFloor && opts.NotBefore.After(limit) {
		opts.NotBefore = limit
	}
	return opts, nil
}

// ListKeys implements workqueue.QueueServiceServer.
func (s *QueueServer) ListKeys(ctx context.Context, req *workqueue.ListKeysRequest) (*workqueue.ListKeysResponse, error) {
	if err := s.checkQueue(req.GetQueue()); err != nil {
		return nil, err
	}
	if ps := req.GetPageSize(); ps < 0 || ps > maxListPageSize {
		return nil, status.Errorf(codes.InvalidArgument, "page size %d isn't between 0 and %d", ps, maxListPageSize)
	}
	for _, state := range req.GetStates() {
		if _, ok := workqueue.KeyState_Status_name[int32(state)]; !ok || state == workqueue.KeyState_UNKNOWN {
			return nil, status.Errorf(codes.InvalidArgument, "unknown state %d", state)
		}
	}
	resp, err := s.wq.ListKeys(ctx, req)
	if err != nil {
		return nil, toStatus(err)
	}
	return resp, nil
}

// checkQueue refuses a request for a queue this server doesn't serve, so a
// caller pointed at the wrong endpoint can't read or write the wrong queue.
func (s *QueueServer) checkQueue(queue string) error {
	if queue != s.name {
		return status.Errorf(codes.NotFound, "queue %q isn't served here, only %q", queue, s.name)
	}
	return nil
}

// toStatus keeps the code of a status error from the backend, maps a
// canceled or expired call to its own code, and reports any other error,
// storage errors included, as internal.
func toStatus(err error) error {
	if s, ok := status.FromError(err); ok {
		return s.Err()
	}
	if errors.Is(err, context.Canceled) || errors.Is(err, context.DeadlineExceeded) {
		return status.FromContextError(err).Err()
	}
	return status.Errorf(codes.Internal, "%v", err)
}
