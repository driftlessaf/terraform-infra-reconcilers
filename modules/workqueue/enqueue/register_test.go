/*
Copyright 2026 Chainguard, Inc.
SPDX-License-Identifier: Apache-2.0
*/

package enqueue

import (
	"context"
	"net"
	"testing"

	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/status"

	"chainguard.dev/driftlessaf/workqueue"
	"chainguard.dev/driftlessaf/workqueue/inmem"
)

// listingBackend serves QueueService with an empty queue.
type listingBackend struct {
	workqueue.Interface
}

func (listingBackend) Enqueue(context.Context, string, workqueue.Options) (workqueue.EnqueueResponse_Result, error) {
	return workqueue.EnqueueResponse_QUEUED, nil
}

func (listingBackend) ListKeys(context.Context, *workqueue.ListKeysRequest) (*workqueue.ListKeysResponse, error) {
	return &workqueue.ListKeysResponse{}, nil
}

func TestRegisterQueueService(t *testing.T) {
	for _, tc := range []struct {
		name     string
		queue    string
		wq       workqueue.Interface
		wantErr  bool
		wantCode codes.Code
	}{{
		name:     "a named queue is served",
		queue:    "q",
		wq:       listingBackend{},
		wantCode: codes.OK,
	}, {
		name:     "an unnamed queue isn't served",
		queue:    "",
		wq:       listingBackend{},
		wantCode: codes.Unimplemented,
	}, {
		name:    "a backend without QueueService is refused",
		queue:   "q",
		wq:      inmem.NewWorkQueue(1),
		wantErr: true,
	}} {
		t.Run(tc.name, func(t *testing.T) {
			srv := grpc.NewServer()
			err := RegisterQueueService(srv, tc.queue, tc.wq)
			if (err != nil) != tc.wantErr {
				t.Fatalf("RegisterQueueService() error: got = %v, want error = %t", err, tc.wantErr)
			}
			if tc.wantErr {
				return
			}

			lis, err := net.Listen("tcp", "127.0.0.1:0")
			if err != nil {
				t.Fatal(err)
			}
			go func() { _ = srv.Serve(lis) }()
			t.Cleanup(srv.Stop)
			conn, err := grpc.NewClient(lis.Addr().String(), grpc.WithTransportCredentials(insecure.NewCredentials()))
			if err != nil {
				t.Fatal(err)
			}
			t.Cleanup(func() { _ = conn.Close() })

			_, err = workqueue.NewQueueServiceClient(conn).ListKeys(t.Context(), &workqueue.ListKeysRequest{Queue: tc.queue})
			if got := status.Code(err); got != tc.wantCode {
				t.Errorf("ListKeys code: got = %v, want = %v", got, tc.wantCode)
			}
		})
	}
}
