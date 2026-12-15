/*
Copyright 2026 Chainguard, Inc.
SPDX-License-Identifier: Apache-2.0
*/

package main

import (
	"context"
	"os"
	"os/signal"
	"syscall"

	"chainguard.dev/go-grpc-kit/pkg/duplex"
	"cloud.google.com/go/storage"
	"github.com/chainguard-dev/clog"
	_ "github.com/chainguard-dev/clog/gcp/init"
	"github.com/sethvargo/go-envconfig"
	"google.golang.org/grpc"
	"google.golang.org/grpc/credentials/insecure"

	"chainguard.dev/driftlessaf/workqueue"
	"chainguard.dev/driftlessaf/workqueue/gcs"
	"chainguard.dev/terraform-infra-reconcilers/modules/workqueue/enqueue"
	"github.com/chainguard-dev/terraform-infra-common/pkg/httpmetrics"
)

var env = envconfig.MustProcess(context.Background(), &struct {
	Port        int    `env:"PORT"`                  // required; enforced in main()
	Concurrency int    `env:"WORKQUEUE_CONCURRENCY"` // required; enforced in main()
	Mode        string `env:"WORKQUEUE_MODE"`        // required; enforced in main()
	// The queue's name. QueueService is served only when it is set, since
	// receivers deployed outside this module don't set it.
	Name   string `env:"WORKQUEUE_NAME"`
	Bucket string `env:"WORKQUEUE_BUCKET"`
}{})

func main() {
	ctx, cancel := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer cancel()

	if env.Port == 0 {
		clog.FatalContextf(ctx, "PORT is required")
	}
	if env.Concurrency == 0 {
		clog.FatalContextf(ctx, "WORKQUEUE_CONCURRENCY is required")
	}
	if env.Mode == "" {
		clog.FatalContextf(ctx, "WORKQUEUE_MODE is required")
	}

	go httpmetrics.ServeMetrics()

	d := duplex.New(
		env.Port,
		grpc.WithTransportCredentials(insecure.NewCredentials()),
	)

	var wq workqueue.Interface

	switch env.Mode {
	case "gcs":
		cl, err := storage.NewClient(ctx)
		if err != nil {
			clog.FatalContextf(ctx, "Failed to create client: %v", err)
		}

		wq = gcs.NewWorkQueue(cl.Bucket(env.Bucket), env.Concurrency)

	default:
		clog.FatalContextf(ctx, "Unsupported mode: %q", env.Mode)
	}

	workqueue.RegisterWorkqueueServiceServer(d.Server, enqueue.NewServer(wq))
	if err := enqueue.RegisterQueueService(d.Server, env.Name, wq); err != nil {
		clog.FatalContextf(ctx, "RegisterQueueService() = %v", err)
	}
	if err := d.ListenAndServe(ctx); err != nil {
		clog.FatalContextf(ctx, "ListenAndServe() = %v", err)
	}
}
