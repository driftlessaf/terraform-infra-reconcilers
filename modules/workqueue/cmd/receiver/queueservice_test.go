/*
Copyright 2026 Chainguard, Inc.
SPDX-License-Identifier: Apache-2.0
*/

package main

import (
	"net"
	"strings"
	"testing"

	"cloud.google.com/go/storage"
	"github.com/fsouza/fake-gcs-server/fakestorage"
	"google.golang.org/grpc"
	"google.golang.org/grpc/credentials/insecure"

	"chainguard.dev/driftlessaf/workqueue"
	"chainguard.dev/driftlessaf/workqueue/conformance"
	"chainguard.dev/driftlessaf/workqueue/gcs"
	"chainguard.dev/terraform-infra-reconcilers/modules/workqueue/enqueue"
)

const testQueue = "test-queue"

func TestQueueServiceOnGCS(t *testing.T) {
	conformance.TestQueueService(t, func(t *testing.T) conformance.QueueServiceFixture {
		bucket := fakeBucket(t)
		backend := gcs.NewWorkQueue(bucket, 100, gcs.WithIdentity("conformance"))
		return conformance.QueueServiceFixture{
			Client:  serve(t, backend),
			Queue:   testQueue,
			Backend: backend,
		}
	})
}

func TestQueueKeepsAcceptingWhatItDid(t *testing.T) {
	// Too long to be claimed, but short enough to queue: Queue, which serves
	// Process, still accepts it, as it did before QueueService existed.
	key := strings.Repeat("k", 1024-len("in-progress/")+1)
	if err := gcs.NewWorkQueue(fakeBucket(t), 100).Queue(t.Context(), key, workqueue.Options{}); err != nil {
		t.Errorf("Queue: got = %v, want = nil", err)
	}
}

func TestListKeysTakesAnyPageSize(t *testing.T) {
	backend := gcs.NewWorkQueue(fakeBucket(t), 100).(workqueue.QueueServiceBackend)
	if _, err := backend.Enqueue(t.Context(), "k", workqueue.Options{}); err != nil {
		t.Fatalf("Enqueue: %v", err)
	}
	// QueueServer refuses these sizes, but a direct caller of the backend
	// gets the default or the most instead.
	for _, size := range []int32{-1, 0, 5000} {
		resp, err := backend.ListKeys(t.Context(), &workqueue.ListKeysRequest{PageSize: size})
		if err != nil {
			t.Fatalf("ListKeys(page size %d): %v", size, err)
		}
		if len(resp.GetKeys()) != 1 {
			t.Errorf("ListKeys(page size %d): got = %v, want one key", size, resp.GetKeys())
		}
	}
}

// fakeBucket returns an empty bucket on a fake GCS server.
func fakeBucket(t *testing.T) *storage.BucketHandle {
	t.Helper()
	server, err := fakestorage.NewServerWithOptions(fakestorage.Options{Scheme: "http"})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(server.Stop)
	server.CreateBucketWithOpts(fakestorage.CreateBucketOpts{Name: "queue"})
	client := server.Client()
	t.Cleanup(func() { _ = client.Close() })
	return client.Bucket("queue")
}

// serve serves backend's QueueService on a local port and returns a client.
func serve(t *testing.T, backend workqueue.Interface) workqueue.QueueServiceClient {
	t.Helper()
	lis, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	srv := grpc.NewServer()
	workqueue.RegisterQueueServiceServer(srv, enqueue.NewQueueServer(testQueue, backend.(workqueue.QueueServiceBackend)))
	go func() { _ = srv.Serve(lis) }()
	t.Cleanup(srv.Stop)

	conn, err := grpc.NewClient(lis.Addr().String(), grpc.WithTransportCredentials(insecure.NewCredentials()))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = conn.Close() })
	return workqueue.NewQueueServiceClient(conn)
}
