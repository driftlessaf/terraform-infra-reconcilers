/*
Copyright 2026 Chainguard, Inc.
SPDX-License-Identifier: Apache-2.0
*/

package main

import (
	"context"
	"errors"
	"fmt"
	"net"
	"net/http"
	"os"
	"os/signal"
	"syscall"
	"time"

	"cloud.google.com/go/storage"
	"github.com/chainguard-dev/clog"
	_ "github.com/chainguard-dev/clog/gcp/init"
	"github.com/sethvargo/go-envconfig"

	"chainguard.dev/driftlessaf/workqueue"
	"chainguard.dev/driftlessaf/workqueue/dispatcher"
	"chainguard.dev/driftlessaf/workqueue/gcs"
	"chainguard.dev/terraform-infra-reconcilers/modules/workqueue/dispatchcontrol"
	"github.com/chainguard-dev/clog/gcp"
	"github.com/chainguard-dev/terraform-infra-common/pkg/httpmetrics"
)

type envConfig struct {
	DispatchControl dispatchcontrol.Config `env:",prefix=WORKQUEUE_DISPATCH_CONTROL_"`
	// Port is required; enforced in main().
	Port int `env:"PORT"`
	// Concurrency is required; enforced in main().
	Concurrency           int `env:"WORKQUEUE_CONCURRENCY"`
	OwnerConcurrency      int `env:"WORKQUEUE_OWNER_CONCURRENCY,default=0"`
	CandidateWindowFactor int `env:"WORKQUEUE_CANDIDATE_WINDOW_FACTOR,default=0"`
	// DispatchPeriod is the minimum spacing between admitted dispatch passes.
	DispatchPeriod time.Duration `env:"WORKQUEUE_DISPATCH_PERIOD,default=1s"`
	// BatchSize is required; enforced in main().
	BatchSize int `env:"WORKQUEUE_BATCH_SIZE"`
	// Mode is required; enforced in main().
	Mode   string `env:"WORKQUEUE_MODE"`
	Bucket string `env:"WORKQUEUE_BUCKET"`
	// Target is required; enforced in main().
	Target string `env:"WORKQUEUE_TARGET"`
	// MaxRetry: 0 means unlimited retries.
	MaxRetry                      int           `env:"WORKQUEUE_MAX_RETRY,default=0"`
	ScheduledWaitWarningThreshold time.Duration `env:"WORKQUEUE_SCHEDULED_WAIT_WARNING_THRESHOLD,default=0s"`
	// BackoffFloor keeps a failed key's backoff and attempt count when the
	// key is enqueued again during that backoff. Off, such an enqueue is new
	// input: it cuts the wait short and starts the attempts again, so a key
	// enqueued more often than its backoff lasts does not reach MaxRetry.
	BackoffFloor bool `env:"WORKQUEUE_BACKOFF_FLOOR,default=false"`
	// Identity is recorded as the owner of keys this dispatcher claims. The
	// module sets it to the dispatcher's region.
	Identity string `env:"WORKQUEUE_OWNER"`

	// Optional: emit dispatch errors as CloudEvents.
	// When ErrorEventIngressURI is empty, error events are disabled.
	ErrorEventIngressURI string `env:"ERROR_EVENT_INGRESS_URI"`
	WorkqueueName        string `env:"WORKQUEUE_NAME"`
}

var env = envconfig.MustProcess(context.Background(), &envConfig{})

func main() {
	ctx, cancel := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer cancel()

	if env.Port == 0 {
		clog.FatalContextf(ctx, "PORT is required")
	}
	if env.Concurrency == 0 {
		clog.FatalContextf(ctx, "WORKQUEUE_CONCURRENCY is required")
	}
	if env.BatchSize == 0 {
		clog.FatalContextf(ctx, "WORKQUEUE_BATCH_SIZE is required")
	}
	if env.Mode == "" {
		clog.FatalContextf(ctx, "WORKQUEUE_MODE is required")
	}
	if env.Target == "" {
		clog.FatalContextf(ctx, "WORKQUEUE_TARGET is required")
	}

	go httpmetrics.ServeMetrics()

	var gate dispatcher.PassGate
	var wq workqueue.Interface
	switch env.Mode {
	case "gcs":
		cl, err := storage.NewClient(ctx)
		if err != nil {
			clog.FatalContextf(ctx, "Failed to create client: %v", err)
		}
		defer cl.Close()
		gate, err = env.DispatchControl.New(cl, env.Bucket)
		if err != nil {
			clog.FatalContextf(ctx, "configure dispatch control: %v", err)
		}
		wq = gcs.NewWorkQueue(cl.Bucket(env.Bucket), env.Concurrency,
			gcs.WithIdentity(env.Identity),
			gcs.WithScheduledWaitWarningThreshold(env.ScheduledWaitWarningThreshold),
		)

	default:
		clog.FatalContextf(ctx, "Unsupported mode: %q", env.Mode)
	}

	client, err := workqueue.NewWorkqueueClient(ctx, env.Target)
	if err != nil {
		clog.FatalContextf(ctx, "failed to create client: %v", err)
	}
	defer client.Close()

	listener, err := net.Listen("tcp", fmt.Sprintf(":%d", env.Port))
	if err != nil {
		clog.FatalContextf(ctx, "listen: %v", err)
	}
	if err := serve(ctx, listener, wq, env.Concurrency, env.BatchSize, env.MaxRetry, dispatcher.ServiceCallback(client),
		append(dispatcherOptions(ctx, env), dispatcher.WithPassGate(gate))...,
	); err != nil {
		clog.FatalContextf(ctx, "serve: %v", err)
	}
}

func serve(ctx context.Context, listener net.Listener, wq workqueue.Interface, concurrency, batchSize, maxRetry int, callback dispatcher.Callback, opts ...dispatcher.Option) error {
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()
	opts = append(opts, dispatcher.WithShutdownContext(ctx))
	protocols := new(http.Protocols)
	protocols.SetHTTP1(true)
	protocols.SetUnencryptedHTTP2(true)
	server := &http.Server{
		BaseContext:       func(net.Listener) context.Context { return ctx },
		Handler:           gcp.WithCloudTraceContext(dispatcher.Handler(wq, concurrency, batchSize, callback, maxRetry, opts...)),
		ReadHeaderTimeout: 10 * time.Second,
		Protocols:         protocols,
	}
	shutdownDone := make(chan struct{})
	go func() {
		defer close(shutdownDone)
		<-ctx.Done()
		clog.InfoContext(ctx, "Dispatcher process shutdown started", "context_error", ctx.Err())
		// Leave time for queue cleanup before Cloud Run's termination grace ends.
		shutdownCtx, stop := context.WithTimeout(context.WithoutCancel(ctx), 8*time.Second)
		defer stop()
		if err := server.Shutdown(shutdownCtx); err != nil {
			clog.WarnContextf(ctx, "dispatcher shutdown: %v", err)
		}
	}()
	err := server.Serve(listener)
	cancel()
	<-shutdownDone
	if !errors.Is(err, http.ErrServerClosed) {
		return fmt.Errorf("server: %w", err)
	}
	return nil
}

// dispatcherOptions returns the dispatcher's options as the environment sets
// them.
func dispatcherOptions(ctx context.Context, cfg *envConfig) []dispatcher.Option {
	return []dispatcher.Option{
		dispatcher.WithOwnerConcurrency(cfg.OwnerConcurrency),
		dispatcher.WithCandidateWindowFactor(cfg.CandidateWindowFactor),
		dispatcher.WithDispatchPeriod(cfg.DispatchPeriod),
		dispatcher.WithErrorIngressURI(ctx, cfg.ErrorEventIngressURI, cfg.WorkqueueName),
		dispatcher.WithBackoffFloor(backoffFloor(cfg.BackoffFloor)),
	}
}

// backoffFloor selects the keys whose failure backoff an enqueue cannot cut
// short: every key when on, none when off.
func backoffFloor(on bool) func(string) bool {
	if !on {
		return nil
	}
	return func(string) bool { return true }
}
