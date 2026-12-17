/*
Copyright 2026 Chainguard, Inc.
SPDX-License-Identifier: Apache-2.0
*/

package main

import (
	"context"
	"errors"
	"fmt"
	"maps"
	"os"
	"os/signal"
	"slices"
	"syscall"
	"time"

	"cloud.google.com/go/storage"
	"github.com/chainguard-dev/clog"
	_ "github.com/chainguard-dev/clog/gcp/init"
	"github.com/sethvargo/go-envconfig"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"

	"chainguard.dev/driftlessaf/workqueue"
	"chainguard.dev/terraform-infra-reconcilers/modules/workqueue/requeueledger"
	"github.com/chainguard-dev/terraform-infra-common/pkg/httpmetrics"
)

var env = envconfig.MustProcess(context.Background(), &struct {
	// ReceiverURL and Name point the command at the queue's receiver.
	ReceiverURL string `env:"WORKQUEUE_RECEIVER_URL"`
	Name        string `env:"WORKQUEUE_NAME"`
	// Bucket holds the requeue ledger. The queue itself is only reached
	// through the receiver.
	Bucket string `env:"WORKQUEUE_BUCKET"`
	// All unset requeues every dead letter that is neither queued nor in progress.
	Requeue   requeueledger.Policy `env:",prefix=REENQUEUE_"`
	MaxPerRun int                  `env:"REENQUEUE_MAX_PER_RUN"`
}{})

// limits bound what one drain requeues. The zero value bounds nothing.
type limits struct {
	policy requeueledger.Policy
	// maxPerRun caps the keys one drain queues. Zero is no cap.
	maxPerRun int
	// ledger is nil unless policy is budgeted.
	ledger ledger
}

type ledger interface {
	List(context.Context) (map[string]requeueledger.Entry, error)
	Spend(context.Context, string, requeueledger.Entry) (requeueledger.Entry, error)
	Reset(context.Context, string, requeueledger.Entry) error
}

func main() {
	ctx, cancel := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer cancel()

	go httpmetrics.ServeMetrics()

	var (
		cl     *storage.Client
		bucket *storage.BucketHandle
	)
	if env.Bucket != "" {
		var err error
		cl, err = storage.NewClient(ctx)
		if err != nil {
			clog.FatalContextf(ctx, "Failed to create storage client: %v", err)
		}
		defer cl.Close()
		bucket = cl.Bucket(env.Bucket)
	}

	lim, err := newLimits(env.Requeue, env.MaxPerRun, bucket)
	if err != nil {
		clog.FatalContextf(ctx, "configure requeue limits: %v", err)
	}

	q, closeQueue, err := newQueue(ctx, env.ReceiverURL, env.Name)
	if err != nil {
		clog.FatalContextf(ctx, "configure the queue: %v", err)
	}
	defer closeQueue()

	_, _, failed, err := drain(ctx, q, lim)
	if err != nil {
		clog.FatalContextf(ctx, "Failed to drain workqueue: %v", err)
	}
	if failed > 0 {
		clog.FatalContextf(ctx, "Some keys failed to reenqueue")
	}
}

// newQueue connects to the queue's receiver at receiverURL. Call the
// returned func when done with the queue.
func newQueue(ctx context.Context, receiverURL, name string) (queue, func(), error) {
	if receiverURL == "" || name == "" {
		return queue{}, nil, errors.New("WORKQUEUE_RECEIVER_URL and WORKQUEUE_NAME are required")
	}
	c, err := workqueue.NewQueueClient(ctx, receiverURL)
	if err != nil {
		return queue{}, nil, fmt.Errorf("connect to the receiver: %w", err)
	}
	return queue{name: name, keys: c, states: c}, func() { _ = c.Close() }, nil
}

// queue is the receiver API of the queue drain redrives.
type queue struct {
	name   string
	keys   workqueue.QueueServiceClient
	states workqueue.WorkqueueServiceClient
}

// deadLetters lists every dead-lettered key.
func (q queue) deadLetters(ctx context.Context) ([]*workqueue.KeyState, error) {
	var keys []*workqueue.KeyState
	req := &workqueue.ListKeysRequest{
		Queue:    q.name,
		States:   []workqueue.KeyState_Status{workqueue.KeyState_DEAD_LETTER},
		PageSize: 1000,
	}
	for {
		resp, err := q.keys.ListKeys(ctx, req)
		if err != nil {
			return nil, fmt.Errorf("list dead letters: %w", err)
		}
		keys = append(keys, resp.GetKeys()...)
		switch next := resp.GetNextPageToken(); next {
		case "":
			return keys, nil
		case req.GetPageToken():
			return nil, fmt.Errorf("list dead letters: page token %q repeats", next)
		default:
			req.PageToken = next
		}
	}
}

// newLimits checks the configured limits. It opens the ledger in the queue
// bucket only for a policy that counts requeues, and refuses one without a
// bucket.
func newLimits(policy requeueledger.Policy, maxPerRun int, bucket *storage.BucketHandle) (limits, error) {
	if err := policy.Validate(); err != nil {
		return limits{}, err
	}
	if maxPerRun < 0 {
		return limits{}, errors.New("REENQUEUE_MAX_PER_RUN must not be negative")
	}
	lim := limits{policy: policy, maxPerRun: maxPerRun}
	if policy.Budgeted() {
		if bucket == nil {
			return limits{}, errors.New("a requeue budget needs WORKQUEUE_BUCKET for its ledger")
		}
		lim.ledger = requeueledger.New(bucket)
	}
	return lim, nil
}

// drain queues every dead-lettered key that is neither queued nor in progress
// and that lim allows.
//
// A dead-lettered key stays dead-lettered until it completes, so a key an
// earlier drain queued is still listed while it retries. Queueing it again
// would reset its attempt count, which the retry limit is checked against.
// GetKeyState reads the three states one after another, so a key the
// dispatcher starts between those reads can still be queued again.
//
// Under a budget, a key's requeue is recorded in the ledger before the key is
// queued, so a drain that stops between the two has spent the requeue without
// queueing the key. A ledger entry whose dead letter is gone is deleted: the
// key completed, and its next dead letter starts a new budget.
//
// Each dead-lettered key gets one log line with an action: requeue, skip or
// fail, with its attempts, the requeues recorded for it and the reason.
//
// The error covers ledger and dead-letter enumeration; failed counts per-key
// errors.
func drain(ctx context.Context, q queue, lim limits) (reenqueued, skipped, failed int, err error) {
	// The ledger is read before the dead letters. An entry read here whose key
	// has no dead letter in the later listing belongs to a key that completed.
	// Read the other way round, a key dead-lettered between the two reads
	// would look completed.
	var spent map[string]requeueledger.Entry
	if lim.ledger != nil {
		spent, err = lim.ledger.List(ctx)
		if err != nil {
			return 0, 0, 0, fmt.Errorf("list requeue ledger: %w", err)
		}
	}
	deadLettered, err := q.deadLetters(ctx)
	if err != nil {
		return 0, 0, 0, err
	}

	failed = resetCompleted(ctx, lim.ledger, spent, deadLettered)

	if len(deadLettered) == 0 {
		clog.InfoContext(ctx, "No dead-lettered keys found")
		return 0, 0, failed, nil
	}

	clog.InfoContextf(ctx, "Found %d dead-lettered keys", len(deadLettered))

	now := time.Now()
	queued := 0
	for _, dlk := range deadLettered {
		key := dlk.GetKey()
		attempts, failedTime := int(dlk.GetAttempts()), failedAt(dlk)
		entry := spent[key]
		// decision is the one line per key that carries an action. requeues is
		// read when it is logged, so a requeued key shows the count that
		// includes this requeue.
		decision := func(action, reason string) *clog.Logger {
			return clog.FromContext(ctx).With("key", key, "attempts", attempts, "requeues", entry.Requeues,
				"failed_time", failedTime, "action", action, "reason", reason)
		}
		skip := func(reason string) {
			decision("skip", reason).Infof("Skipping key %s: %s", key, reason)
			skipped++
		}
		fail := func(step string, err error) {
			decision("fail", step).Errorf("Failed to %s key %s: %v", step, key, err)
			failed++
		}

		if lim.maxPerRun > 0 && queued >= lim.maxPerRun {
			skip(fmt.Sprintf("this run reached its limit of %d keys", lim.maxPerRun))
			continue
		}
		if d := lim.policy.Check(attempts, failedTime, entry.Requeues, now); !d.Requeue() {
			reason := string(d.Reason)
			if d.Reason == requeueledger.CoolingOff {
				reason = fmt.Sprintf("%s until %s", reason, d.EligibleAt.UTC().Format(time.RFC3339))
			}
			skip(reason)
			continue
		}

		// The listing cannot answer this: it reports a dead letter that is
		// queued again as dead-lettered.
		state, err := q.states.GetKeyState(ctx, &workqueue.GetKeyStateRequest{Key: key})
		switch {
		case status.Code(err) == codes.NotFound:
			skip("completed since it was listed")
			continue
		case err != nil:
			// The key may be queued or in progress, so it is not queued here.
			fail("get state of", err)
			continue
		case state.GetStatus() != workqueue.KeyState_DEAD_LETTER:
			skip(fmt.Sprintf("status is %v", state.GetStatus()))
			continue
		}

		if lim.ledger != nil {
			// Spent before Enqueue, and never handed back: a requeue the ledger
			// did not record must not happen.
			next, err := lim.ledger.Spend(ctx, key, entry)
			switch {
			case errors.Is(err, requeueledger.ErrChanged):
				skip("another requeuer changed its ledger")
				continue
			case errors.Is(err, requeueledger.ErrKeyTooLong):
				skip("key is too long for a ledger entry")
				continue
			case err != nil:
				fail("record the requeue of", err)
				continue
			}
			entry = next
		}

		clog.InfoContextf(ctx, "Reenqueuing key: %s (failed at: %v, attempts: %d)",
			key, failedTime, attempts)

		queued++
		if _, err := q.keys.Enqueue(ctx, &workqueue.EnqueueRequest{
			Queue: q.name,
			Items: []*workqueue.EnqueueItem{{Key: key, Priority: dlk.GetPriority()}},
		}); err != nil {
			fail("reenqueue", err)
			continue
		}

		reenqueued++
		decision("requeue", string(requeueledger.Eligible)).Infof("Successfully reenqueued key: %s", key)
	}

	clog.InfoContextf(ctx, "Reenqueue complete: %d reenqueued, %d skipped, %d failed", reenqueued, skipped, failed)
	return reenqueued, skipped, failed, nil
}

// failedAt is when dlk was dead-lettered, or zero when the receiver doesn't
// say. A dead letter's queued time is when its dead-letter entry was written,
// so the cooloff and max-age clocks start then.
func failedAt(dlk *workqueue.KeyState) time.Time {
	if dlk.GetQueuedTime() == 0 {
		return time.Time{}
	}
	return time.Unix(dlk.GetQueuedTime(), 0)
}

// resetCompleted deletes the ledger entries in spent whose key has no dead
// letter, and returns how many deletes failed.
func resetCompleted(ctx context.Context, l ledger, spent map[string]requeueledger.Entry, deadLettered []*workqueue.KeyState) (failed int) {
	if len(spent) == 0 {
		return 0
	}
	dead := make(map[string]struct{}, len(deadLettered))
	for _, dlk := range deadLettered {
		dead[dlk.GetKey()] = struct{}{}
	}
	for _, key := range slices.Sorted(maps.Keys(spent)) {
		if _, ok := dead[key]; ok {
			continue
		}
		log := clog.FromContext(ctx).With("key", key, "requeues", spent[key].Requeues)
		switch err := l.Reset(ctx, key, spent[key]); {
		case errors.Is(err, requeueledger.ErrChanged):
			log.Infof("Left requeue ledger of key %s: another requeuer changed it", key)
		case err != nil:
			log.With("error", err).Errorf("Failed to reset requeue ledger of key %s: %v", key, err)
			failed++
		default:
			log.Infof("Reset requeue ledger of key %s: its dead letter is gone", key)
		}
	}
	return failed
}
