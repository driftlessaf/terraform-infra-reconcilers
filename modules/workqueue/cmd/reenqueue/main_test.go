/*
Copyright 2026 Chainguard, Inc.
SPDX-License-Identifier: Apache-2.0
*/

package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"math/rand/v2"
	"slices"
	"strings"
	"testing"
	"time"

	"cloud.google.com/go/storage"
	"github.com/chainguard-dev/clog"
	"github.com/fsouza/fake-gcs-server/fakestorage"
	"github.com/google/go-cmp/cmp"
	"github.com/sethvargo/go-envconfig"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"

	"chainguard.dev/driftlessaf/workqueue"
	"chainguard.dev/driftlessaf/workqueue/inmem"
	"chainguard.dev/terraform-infra-reconcilers/modules/workqueue/requeueledger"
)

func TestDrain(t *testing.T) {
	key := fmt.Sprintf("key-%d", rand.Int64())
	priority := rand.Int64N(1000)
	queue := func(opts workqueue.Options) func(*testing.T, *deadLetterQueue) {
		return func(t *testing.T, q *deadLetterQueue) {
			t.Helper()
			if err := q.Interface.Queue(t.Context(), key, opts); err != nil {
				t.Fatalf("Queue: got = %v, want = nil", err)
			}
		}
	}

	tests := []struct {
		name string
		// setup puts the dead-lettered key in the state the case names.
		setup func(*testing.T, *deadLetterQueue)
		// wantListed is whether Enumerate lists the key as queued.
		wantListed     bool
		wantQueued     []queueCall
		wantReenqueued int
		wantSkipped    int
		wantFailed     int
	}{{
		name:        "queued",
		setup:       queue(workqueue.Options{}),
		wantListed:  true,
		wantSkipped: 1,
	}, {
		name: "in progress",
		setup: func(t *testing.T, q *deadLetterQueue) {
			queue(workqueue.Options{})(t, q)
			_, queued, _, err := q.Interface.Enumerate(t.Context())
			if err != nil {
				t.Fatalf("Enumerate: got = %v, want = nil", err)
			}
			if len(queued) != 1 {
				t.Fatalf("queued keys: got = %d, want = 1", len(queued))
			}
			if _, err := queued[0].Start(t.Context()); err != nil {
				t.Fatalf("Start: got = %v, want = nil", err)
			}
		},
		wantSkipped: 1,
	}, {
		name:        "queued in a backoff",
		setup:       queue(workqueue.Options{NotBefore: time.Now().Add(time.Hour)}),
		wantSkipped: 1,
	}, {
		name:           "dead-lettered only",
		setup:          func(*testing.T, *deadLetterQueue) {},
		wantQueued:     []queueCall{{key: key, priority: priority}},
		wantReenqueued: 1,
	}, {
		name: "completed since Enumerate",
		setup: func(_ *testing.T, q *deadLetterQueue) {
			q.getErr = status.Errorf(codes.NotFound, "key %q not found", key)
		},
		wantSkipped: 1,
	}, {
		name: "Get fails",
		setup: func(_ *testing.T, q *deadLetterQueue) {
			q.getErr = status.Error(codes.Unavailable, "unavailable")
		},
		wantFailed: 1,
	}, {
		name: "Queue fails",
		setup: func(_ *testing.T, q *deadLetterQueue) {
			q.queueErr = errors.New("queue failed")
		},
		wantQueued: []queueCall{{key: key, priority: priority}},
		wantFailed: 1,
	}}

	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			q := &deadLetterQueue{
				Interface: inmem.NewWorkQueue(10),
				dead:      []workqueue.DeadLetteredKey{deadLetteredKey{name: key, priority: priority}},
			}
			tc.setup(t, q)

			_, queued, _, err := q.Enumerate(t.Context())
			if err != nil {
				t.Fatalf("Enumerate: got = %v, want = nil", err)
			}
			listed := slices.ContainsFunc(queued, func(k workqueue.QueuedKey) bool { return k.Name() == key })
			if listed != tc.wantListed {
				t.Fatalf("listed as queued: got = %v, want = %v", listed, tc.wantListed)
			}

			reenqueued, skipped, failed, err := drain(t.Context(), q, nil, limits{})
			if err != nil {
				t.Fatalf("drain: got = %v, want = nil", err)
			}
			if !slices.Equal(q.queued, tc.wantQueued) {
				t.Errorf("Queue calls: got = %v, want = %v", q.queued, tc.wantQueued)
			}
			if reenqueued != tc.wantReenqueued {
				t.Errorf("reenqueued: got = %v, want = %v", reenqueued, tc.wantReenqueued)
			}
			if skipped != tc.wantSkipped {
				t.Errorf("skipped: got = %v, want = %v", skipped, tc.wantSkipped)
			}
			if failed != tc.wantFailed {
				t.Errorf("failed: got = %v, want = %v", failed, tc.wantFailed)
			}
		})
	}
}

func TestDrainEnumerateError(t *testing.T) {
	want := errors.New("enumerate failed")
	q := &deadLetterQueue{Interface: inmem.NewWorkQueue(10), enumerateErr: want}

	if _, _, _, err := drain(t.Context(), q, nil, limits{}); !errors.Is(err, want) {
		t.Errorf("drain: got = %v, want = %v", err, want)
	}
	if len(q.queued) != 0 {
		t.Errorf("Queue calls: got = %v, want = none", q.queued)
	}
}

type queueCall struct {
	key      string
	priority int64
}

// deadLetterQueue adds dead-lettered keys to the in-memory queue, which keeps
// none. Queued and in-progress state stays with the in-memory queue, so
// Enumerate leaves out a key waiting in a backoff while Get reports it.
type deadLetterQueue struct {
	workqueue.Interface
	dead         []workqueue.DeadLetteredKey
	enumerateErr error
	getErr       error
	queueErr     error
	// crash stops the process inside Queue, before the key is queued.
	crash  bool
	queued []queueCall
}

// crashed is what a Queue call panics with when the queue's crash is set.
type crashed struct{}

func (q *deadLetterQueue) Enumerate(ctx context.Context) ([]workqueue.ObservedInProgressKey, []workqueue.QueuedKey, []workqueue.DeadLetteredKey, error) {
	if q.enumerateErr != nil {
		return nil, nil, nil, q.enumerateErr
	}
	wip, next, _, err := q.Interface.Enumerate(ctx)
	return wip, next, q.dead, err
}

// Get reports a key that is neither in progress nor queued as dead-lettered
// when it is one of q.dead, the order of lookups the storage-backed queue uses.
func (q *deadLetterQueue) Get(ctx context.Context, key string) (*workqueue.KeyState, error) {
	if q.getErr != nil {
		return nil, q.getErr
	}
	state, err := q.Interface.Get(ctx, key)
	if status.Code(err) != codes.NotFound {
		return state, err
	}
	for _, dlk := range q.dead {
		if dlk.Name() == key {
			return &workqueue.KeyState{
				Key:      key,
				Status:   workqueue.KeyState_DEAD_LETTER,
				Priority: dlk.Priority(),
			}, nil
		}
	}
	return nil, err
}

func (q *deadLetterQueue) Queue(_ context.Context, key string, opts workqueue.Options) error {
	if q.crash {
		panic(crashed{})
	}
	q.queued = append(q.queued, queueCall{key: key, priority: opts.Priority})
	return q.queueErr
}

type deadLetteredKey struct {
	name     string
	priority int64
	attempts int
	failed   time.Time
}

func (k deadLetteredKey) Name() string             { return k.name }
func (k deadLetteredKey) Priority() int64          { return k.priority }
func (k deadLetteredKey) GetFailedTime() time.Time { return k.failed }
func (k deadLetteredKey) GetAttempts() int         { return k.attempts }

func TestDrainHeldBeforeQueueAccess(t *testing.T) {
	a, b, c, err := drain(t.Context(), nil, func(context.Context) (func(error) error, error) { return nil, nil }, limits{})
	if err != nil || a != 0 || b != 0 || c != 0 {
		t.Fatalf("held drain = %d, %d, %d, %v", a, b, c, err)
	}
}

func TestDrainReportsAdmittedOutcome(t *testing.T) {
	for _, tc := range []struct {
		name         string
		queueErr     error
		enumerateErr error
		wantWrites   int
	}{
		{name: "clean drain", wantWrites: 1},
		{name: "failed queue write", queueErr: errors.New("queue write failed"), wantWrites: 1},
		{name: "read-only enumeration failure", enumerateErr: errors.New("enumeration failed")},
	} {
		t.Run(tc.name, func(t *testing.T) {
			q := &deadLetterQueue{
				Interface:    inmem.NewWorkQueue(10),
				dead:         []workqueue.DeadLetteredKey{deadLetteredKey{name: "key", priority: 1}},
				queueErr:     tc.queueErr,
				enumerateErr: tc.enumerateErr,
			}
			completed := 0
			gate := func(context.Context) (func(error) error, error) {
				return func(outcome error) error {
					completed++
					if (outcome != nil) != (tc.queueErr != nil) {
						t.Errorf("completion outcome: got = %v, want failure = %v", outcome, tc.queueErr != nil)
					}
					return nil
				}, nil
			}
			reenqueued, _, failed, err := drain(t.Context(), q, gate, limits{})
			if !errors.Is(err, tc.enumerateErr) {
				t.Errorf("drain error: got = %v, want = %v", err, tc.enumerateErr)
			}
			if completed != 1 || len(q.queued) != tc.wantWrites || reenqueued+failed != tc.wantWrites {
				t.Errorf("drain: completions = %d, writes = %d, reenqueued = %d, failed = %d; want one completion and %d write outcomes", completed, len(q.queued), reenqueued, failed, tc.wantWrites)
			}
		})
	}
}

// TestDrainUnsetLimits is the behavior every existing user of the command
// keeps: with no limit set, each dead letter that is neither queued nor in
// progress is queued once, whatever its attempts or age, and no ledger is read
// or written. TestDrain covers the queued and in-progress states.
func TestDrainUnsetLimits(t *testing.T) {
	// Copy the entrypoint config and clear what the test's own environment set.
	cfg := *env
	cfg.Requeue, cfg.MaxPerRun = requeueledger.Policy{}, 0
	if err := envconfig.ProcessWith(t.Context(), &envconfig.Config{
		Target:   &cfg,
		Lookuper: envconfig.MapLookuper(map[string]string{}),
	}); err != nil {
		t.Fatal(err)
	}
	// The bucket is nil: an unset configuration must not open the ledger.
	lim, err := newLimits(cfg.Requeue, cfg.MaxPerRun, nil)
	if err != nil {
		t.Fatalf("newLimits: got = %v, want = nil", err)
	}
	if lim != (limits{}) {
		t.Fatalf("limits: got = %+v, want the zero value", lim)
	}

	now := time.Now()
	q := &deadLetterQueue{Interface: inmem.NewWorkQueue(10)}
	var want []queueCall
	for i, failed := range []time.Time{{}, now, now.Add(-time.Minute), now.Add(-24 * time.Hour), now.Add(-10 * 365 * 24 * time.Hour)} {
		for _, attempts := range []int{0, 1, 5, 1000} {
			k := deadLetteredKey{
				name:     fmt.Sprintf("key-%d-%d", i, attempts),
				priority: rand.Int64N(1000),
				attempts: attempts,
				failed:   failed,
			}
			q.dead = append(q.dead, k)
			want = append(want, queueCall{key: k.name, priority: k.priority})
		}
	}

	// A second drain finds the same dead letters, as it does while nothing
	// completes them, and queues each again.
	for range 2 {
		q.queued = nil
		reenqueued, skipped, failed, err := drain(t.Context(), q, nil, lim)
		if err != nil {
			t.Fatalf("drain: got = %v, want = nil", err)
		}
		if diff := cmp.Diff(want, q.queued, cmp.AllowUnexported(queueCall{})); diff != "" {
			t.Errorf("Queue calls (-want +got):\n%s", diff)
		}
		if reenqueued != len(want) || skipped != 0 || failed != 0 {
			t.Errorf("drain: got = %d reenqueued, %d skipped, %d failed; want = %d, 0, 0", reenqueued, skipped, failed, len(want))
		}
	}
}

func TestNewLimits(t *testing.T) {
	_, bucket := ledgerFixture(t)
	for _, tc := range []struct {
		name       string
		policy     requeueledger.Policy
		maxPerRun  int
		wantLedger bool
		wantErr    bool
	}{
		{name: "unset"},
		{name: "filters only", policy: requeueledger.Policy{MinAttempts: 5, Cooloff: time.Hour, MaxAge: 24 * time.Hour}, maxPerRun: 50},
		{name: "budget", policy: requeueledger.Policy{MaxRequeues: 3}, wantLedger: true},
		{name: "negative budget", policy: requeueledger.Policy{MaxRequeues: -1}, wantErr: true},
		{name: "negative per-run limit", maxPerRun: -1, wantErr: true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			lim, err := newLimits(tc.policy, tc.maxPerRun, bucket)
			if (err != nil) != tc.wantErr {
				t.Fatalf("newLimits: got = %v, want error = %v", err, tc.wantErr)
			}
			if got := lim.ledger != nil; got != tc.wantLedger {
				t.Errorf("ledger opened: got = %v, want = %v", got, tc.wantLedger)
			}
		})
	}
}

func TestRequeueEnvironment(t *testing.T) {
	cfg := *env
	cfg.Requeue, cfg.MaxPerRun = requeueledger.Policy{}, 0
	if err := envconfig.ProcessWith(t.Context(), &envconfig.Config{
		Target: &cfg,
		Lookuper: envconfig.MapLookuper(map[string]string{
			"REENQUEUE_MIN_ATTEMPTS": "5",
			"REENQUEUE_MAX_REQUEUES": "3",
			"REENQUEUE_COOLOFF":      "1h",
			"REENQUEUE_MAX_AGE":      "168h",
			"REENQUEUE_MAX_PER_RUN":  "50",
		}),
	}); err != nil {
		t.Fatal(err)
	}
	want := requeueledger.Policy{MinAttempts: 5, MaxRequeues: 3, Cooloff: time.Hour, MaxAge: 168 * time.Hour}
	if cfg.Requeue != want {
		t.Errorf("policy: got = %+v, want = %+v", cfg.Requeue, want)
	}
	if cfg.MaxPerRun != 50 {
		t.Errorf("max per run: got = %d, want = 50", cfg.MaxPerRun)
	}
}

// TestDrainLimits sets one limit at a time over dead letters that an unlimited
// drain would all queue.
func TestDrainLimits(t *testing.T) {
	now := time.Now()
	ago := func(d time.Duration) time.Time { return now.Add(-d) }

	for _, tc := range []struct {
		name      string
		policy    requeueledger.Policy
		maxPerRun int
		// spent is the requeues recorded for each key before the drain.
		spent      map[string]int
		dead       []deadLetteredKey
		wantQueued []string
	}{{
		name:   "min attempts leaves a key that kept retries to a person",
		policy: requeueledger.Policy{MinAttempts: 5},
		dead: []deadLetteredKey{
			{name: "immediate", attempts: 1},
			{name: "one short", attempts: 4},
			{name: "exhausted", attempts: 5},
			{name: "over", attempts: 6},
		},
		wantQueued: []string{"exhausted", "over"},
	}, {
		name:   "max requeues",
		policy: requeueledger.Policy{MaxRequeues: 2},
		spent:  map[string]int{"once": 1, "twice": 2, "thrice": 3},
		dead: []deadLetteredKey{
			{name: "never"}, {name: "once"}, {name: "twice"}, {name: "thrice"},
		},
		wantQueued: []string{"never", "once"},
	}, {
		name:   "cooloff waits after the failure",
		policy: requeueledger.Policy{Cooloff: time.Hour},
		dead: []deadLetteredKey{
			{name: "fresh", failed: ago(30 * time.Minute)},
			{name: "rested", failed: ago(90 * time.Minute)},
			{name: "untimed"},
		},
		wantQueued: []string{"rested"},
	}, {
		name:   "cooloff doubles for each requeue spent",
		policy: requeueledger.Policy{Cooloff: time.Hour, MaxRequeues: 5},
		spent:  map[string]int{"once at 90m": 1, "once at 150m": 1, "twice at 150m": 2, "twice at 5h": 2},
		dead: []deadLetteredKey{
			{name: "never at 90m", failed: ago(90 * time.Minute)},
			{name: "once at 90m", failed: ago(90 * time.Minute)},
			{name: "once at 150m", failed: ago(150 * time.Minute)},
			{name: "twice at 150m", failed: ago(150 * time.Minute)},
			{name: "twice at 5h", failed: ago(5 * time.Hour)},
		},
		wantQueued: []string{"never at 90m", "once at 150m", "twice at 5h"},
	}, {
		name:   "max age leaves old dead letters alone",
		policy: requeueledger.Policy{MaxAge: 24 * time.Hour},
		dead: []deadLetteredKey{
			{name: "young", failed: ago(time.Hour)},
			{name: "old", failed: ago(25 * time.Hour)},
			{name: "untimed"},
		},
		wantQueued: []string{"young"},
	}, {
		name:      "max per run",
		maxPerRun: 2,
		dead: []deadLetteredKey{
			{name: "a"}, {name: "b"}, {name: "c"}, {name: "d"},
		},
		wantQueued: []string{"a", "b"},
	}, {
		name:      "max per run counts queued keys, not skipped ones",
		policy:    requeueledger.Policy{MinAttempts: 5},
		maxPerRun: 2,
		dead: []deadLetteredKey{
			{name: "a", attempts: 1}, {name: "b", attempts: 5}, {name: "c", attempts: 1}, {name: "d", attempts: 5}, {name: "e", attempts: 5},
		},
		wantQueued: []string{"b", "d"},
	}} {
		t.Run(tc.name, func(t *testing.T) {
			l, bucket := ledgerFixture(t)
			for key, n := range tc.spent {
				spend(t, l, key, n)
			}
			lim, err := newLimits(tc.policy, tc.maxPerRun, bucket)
			if err != nil {
				t.Fatalf("newLimits: got = %v, want = nil", err)
			}
			q := &deadLetterQueue{Interface: inmem.NewWorkQueue(10)}
			for _, k := range tc.dead {
				q.dead = append(q.dead, k)
			}

			reenqueued, skipped, failed, err := drain(t.Context(), q, nil, lim)
			if err != nil {
				t.Fatalf("drain: got = %v, want = nil", err)
			}
			if diff := cmp.Diff(tc.wantQueued, queuedKeys(q)); diff != "" {
				t.Errorf("queued keys (-want +got):\n%s", diff)
			}
			if want := len(tc.wantQueued); reenqueued != want || skipped != len(tc.dead)-want || failed != 0 {
				t.Errorf("drain: got = %d reenqueued, %d skipped, %d failed; want = %d, %d, 0",
					reenqueued, skipped, failed, want, len(tc.dead)-want)
			}

			// A requeue is recorded exactly when the policy has a budget.
			for _, k := range tc.dead {
				want := tc.spent[k.name]
				if tc.policy.Budgeted() && slices.Contains(tc.wantQueued, k.name) {
					want++
				}
				if got := requeues(t, l, k.name); got != want {
					t.Errorf("ledger of %q: got = %d, want = %d", k.name, got, want)
				}
			}
		})
	}
}

// A key that dead-letters again after every requeue is requeued exactly as
// often as the budget allows, however many drains follow.
func TestDrainRequeuesWithinBudget(t *testing.T) {
	budget := 1 + rand.IntN(4)
	key := fmt.Sprintf("key-%d", rand.Int64())
	l, bucket := ledgerFixture(t)
	lim, err := newLimits(requeueledger.Policy{MaxRequeues: budget}, 0, bucket)
	if err != nil {
		t.Fatal(err)
	}
	// The fake never completes a key, so every drain finds it dead-lettered
	// and neither queued nor in progress.
	q := &deadLetterQueue{
		Interface: inmem.NewWorkQueue(10),
		dead:      []workqueue.DeadLetteredKey{deadLetteredKey{name: key, attempts: 5}},
	}

	for i := range budget + 5 {
		reenqueued, skipped, failed, err := drain(t.Context(), q, nil, lim)
		if err != nil || failed != 0 {
			t.Fatalf("drain %d: got = %d failed, %v; want = 0, nil", i, failed, err)
		}
		wantReenqueued := 0
		if i < budget {
			wantReenqueued = 1
		}
		if reenqueued != wantReenqueued || skipped != 1-wantReenqueued {
			t.Errorf("drain %d: got = %d reenqueued, %d skipped; want = %d, %d", i, reenqueued, skipped, wantReenqueued, 1-wantReenqueued)
		}
	}
	if got := len(q.queued); got != budget {
		t.Errorf("Queue calls: got = %d, want = %d", got, budget)
	}
	if got := requeues(t, l, key); got != budget {
		t.Errorf("ledger: got = %d, want = %d", got, budget)
	}
}

// A drain that stops after it recorded a requeue and before it queued the key
// has spent that requeue. Later drains never make it up.
func TestDrainStoppedBetweenLedgerAndQueue(t *testing.T) {
	for _, tc := range []struct {
		name string
		// stop makes the first drain's Queue call fail to queue the key.
		stop func(*deadLetterQueue)
	}{{
		name: "process stops",
		stop: func(q *deadLetterQueue) { q.crash = true },
	}, {
		name: "Queue fails",
		stop: func(q *deadLetterQueue) { q.queueErr = errors.New("queue failed") },
	}} {
		t.Run(tc.name, func(t *testing.T) {
			const budget = 2
			key := fmt.Sprintf("key-%d", rand.Int64())
			l, bucket := ledgerFixture(t)
			lim, err := newLimits(requeueledger.Policy{MaxRequeues: budget}, 0, bucket)
			if err != nil {
				t.Fatal(err)
			}
			q := &deadLetterQueue{
				Interface: inmem.NewWorkQueue(10),
				dead:      []workqueue.DeadLetteredKey{deadLetteredKey{name: key, attempts: 5}},
			}

			tc.stop(q)
			func() {
				defer func() {
					if r := recover(); r != nil && r != (crashed{}) {
						panic(r)
					}
				}()
				if reenqueued, _, _, _ := drain(t.Context(), q, nil, lim); reenqueued != 0 {
					t.Errorf("stopped drain: got = %d reenqueued, want = 0", reenqueued)
				}
			}()
			if got := requeues(t, l, key); got != 1 {
				t.Fatalf("ledger after the stopped drain: got = %d, want = 1", got)
			}

			q.crash, q.queueErr, q.queued = false, nil, nil
			for i := range budget + 3 {
				if _, _, failed, err := drain(t.Context(), q, nil, lim); err != nil || failed != 0 {
					t.Fatalf("drain %d: got = %d failed, %v; want = 0, nil", i, failed, err)
				}
			}
			if got := len(q.queued); got != budget-1 {
				t.Errorf("keys queued after the stopped drain: got = %d, want = %d", got, budget-1)
			}
			if got := requeues(t, l, key); got != budget {
				t.Errorf("ledger: got = %d, want = %d", got, budget)
			}
		})
	}
}

// A requeue the ledger did not record does not happen.
func TestDrainLedgerFailures(t *testing.T) {
	for _, tc := range []struct {
		name        string
		ledger      func(*requeueledger.Ledger) ledger
		wantSkipped int
		wantFailed  int
		wantErr     bool
	}{{
		name: "write fails",
		ledger: func(l *requeueledger.Ledger) ledger {
			return faultyLedger{ledger: l, spendErr: errors.New("unavailable")}
		},
		wantFailed: 1,
	}, {
		name: "another requeuer spent the entry this drain read",
		ledger: func(l *requeueledger.Ledger) ledger {
			return faultyLedger{ledger: l, stale: map[string]requeueledger.Entry{}}
		},
		wantSkipped: 1,
	}, {
		name: "list fails",
		ledger: func(l *requeueledger.Ledger) ledger {
			return faultyLedger{ledger: l, listErr: errors.New("unavailable")}
		},
		wantErr: true,
	}} {
		t.Run(tc.name, func(t *testing.T) {
			key := fmt.Sprintf("key-%d", rand.Int64())
			l, _ := ledgerFixture(t)
			// The other requeuer's requeue, recorded after the stale read.
			spend(t, l, key, 1)
			q := &deadLetterQueue{
				Interface: inmem.NewWorkQueue(10),
				dead:      []workqueue.DeadLetteredKey{deadLetteredKey{name: key, attempts: 5}},
			}
			lim := limits{policy: requeueledger.Policy{MaxRequeues: 5}, ledger: tc.ledger(l)}

			reenqueued, skipped, failed, err := drain(t.Context(), q, nil, lim)
			if (err != nil) != tc.wantErr {
				t.Fatalf("drain: got = %v, want error = %v", err, tc.wantErr)
			}
			if reenqueued != 0 || skipped != tc.wantSkipped || failed != tc.wantFailed {
				t.Errorf("drain: got = %d reenqueued, %d skipped, %d failed; want = 0, %d, %d",
					reenqueued, skipped, failed, tc.wantSkipped, tc.wantFailed)
			}
			if len(q.queued) != 0 {
				t.Errorf("Queue calls: got = %v, want = none", q.queued)
			}
			if got := requeues(t, l, key); got != 1 {
				t.Errorf("ledger: got = %d, want = 1", got)
			}
		})
	}
}

// Once a key's dead letter is gone the key completed: its ledger entry is
// deleted and its next dead letter starts a new budget.
func TestDrainResetsLedgerAfterCompletion(t *testing.T) {
	l, bucket := ledgerFixture(t)
	lim, err := newLimits(requeueledger.Policy{MaxRequeues: 1}, 0, bucket)
	if err != nil {
		t.Fatal(err)
	}
	done := deadLetteredKey{name: fmt.Sprintf("done-%d", rand.Int64()), attempts: 5}
	stuck := deadLetteredKey{name: fmt.Sprintf("stuck-%d", rand.Int64()), attempts: 5}
	q := &deadLetterQueue{Interface: inmem.NewWorkQueue(10), dead: []workqueue.DeadLetteredKey{done, stuck}}
	drainOK := func() {
		t.Helper()
		if _, _, failed, err := drain(t.Context(), q, nil, lim); err != nil || failed != 0 {
			t.Fatalf("drain: got = %d failed, %v; want = 0, nil", failed, err)
		}
	}

	drainOK()
	if got, want := queuedKeys(q), []string{done.name, stuck.name}; !slices.Equal(got, want) {
		t.Fatalf("queued keys: got = %v, want = %v", got, want)
	}

	// done completes, which deletes its dead letter. stuck stays dead-lettered.
	q.dead, q.queued = []workqueue.DeadLetteredKey{stuck}, nil
	drainOK()
	if len(q.queued) != 0 {
		t.Errorf("Queue calls with the budget spent: got = %v, want = none", q.queued)
	}
	if got := requeues(t, l, done.name); got != 0 {
		t.Errorf("ledger of the completed key: got = %d, want = 0", got)
	}
	if got := requeues(t, l, stuck.name); got != 1 {
		t.Errorf("ledger of the key still dead-lettered: got = %d, want = 1", got)
	}

	// done fails again later. It is requeued again; stuck is not.
	q.dead = []workqueue.DeadLetteredKey{done, stuck}
	drainOK()
	if got, want := queuedKeys(q), []string{done.name}; !slices.Equal(got, want) {
		t.Errorf("queued keys after the reset: got = %v, want = %v", got, want)
	}
}

// A key whose ledger entry would not fit in an object name has no budget to
// spend. It is left alone, and it does not fail the drain.
func TestDrainSkipsKeyTooLongForLedger(t *testing.T) {
	_, bucket := ledgerFixture(t)
	lim, err := newLimits(requeueledger.Policy{MaxRequeues: 3}, 0, bucket)
	if err != nil {
		t.Fatal(err)
	}
	// The longest key the queue's own prefixes leave room for.
	long := strings.Repeat("k", 1024-len("dead-letter/"))
	q := &deadLetterQueue{
		Interface: inmem.NewWorkQueue(10),
		dead: []workqueue.DeadLetteredKey{
			deadLetteredKey{name: long, attempts: 5},
			deadLetteredKey{name: "short", attempts: 5},
		},
	}

	reenqueued, skipped, failed, err := drain(t.Context(), q, nil, lim)
	if err != nil {
		t.Fatalf("drain: got = %v, want = nil", err)
	}
	if reenqueued != 1 || skipped != 1 || failed != 0 {
		t.Errorf("drain: got = %d reenqueued, %d skipped, %d failed; want = 1, 1, 0", reenqueued, skipped, failed)
	}
	if got, want := queuedKeys(q), []string{"short"}; !slices.Equal(got, want) {
		t.Errorf("queued keys: got = %v, want = %v", got, want)
	}
}

// A ledger entry that cannot be reset fails the drain. One that another
// requeuer changed since it was read is that requeuer's to keep.
func TestDrainLedgerResetFailures(t *testing.T) {
	for _, tc := range []struct {
		name       string
		resetErr   error
		wantFailed int
	}{{
		name:       "delete fails",
		resetErr:   errors.New("unavailable"),
		wantFailed: 1,
	}, {
		name:     "another requeuer changed the entry",
		resetErr: fmt.Errorf("%w: key", requeueledger.ErrChanged),
	}} {
		t.Run(tc.name, func(t *testing.T) {
			completed := fmt.Sprintf("completed-%d", rand.Int64())
			dead := fmt.Sprintf("dead-%d", rand.Int64())
			l, _ := ledgerFixture(t)
			// completed has a ledger entry and no dead letter.
			spend(t, l, completed, 1)
			lim := limits{
				policy: requeueledger.Policy{MaxRequeues: 5},
				ledger: faultyLedger{ledger: l, resetErr: tc.resetErr},
			}

			// With and without other dead letters: both paths report the reset.
			for _, deadLetters := range [][]workqueue.DeadLetteredKey{
				nil,
				{deadLetteredKey{name: dead, attempts: 5}},
			} {
				q := &deadLetterQueue{Interface: inmem.NewWorkQueue(10), dead: deadLetters}
				reenqueued, skipped, failed, err := drain(t.Context(), q, nil, lim)
				if err != nil {
					t.Fatalf("drain: got = %v, want = nil", err)
				}
				if reenqueued != len(deadLetters) || skipped != 0 || failed != tc.wantFailed {
					t.Errorf("drain with %d dead letters: got = %d reenqueued, %d skipped, %d failed; want = %d, 0, %d",
						len(deadLetters), reenqueued, skipped, failed, len(deadLetters), tc.wantFailed)
				}
				if got := requeues(t, l, completed); got != 1 {
					t.Errorf("ledger of the key that was not reset: got = %d, want = 1", got)
				}
			}
		})
	}
}

// Each dead-lettered key gets one line that names the key, its attempts, the
// requeues recorded for it and why it was requeued, skipped or failed.
func TestDrainLogsEachDecision(t *testing.T) {
	now := time.Now()
	l, bucket := ledgerFixture(t)
	spend(t, l, "spent", 2)
	spend(t, l, "once", 1)
	lim, err := newLimits(requeueledger.Policy{MinAttempts: 5, MaxRequeues: 2, Cooloff: time.Hour}, 2, bucket)
	if err != nil {
		t.Fatal(err)
	}
	old := now.Add(-24 * time.Hour)
	q := &deadLetterQueue{Interface: inmem.NewWorkQueue(10), dead: []workqueue.DeadLetteredKey{
		deadLetteredKey{name: "immediate", attempts: 1, failed: old},
		deadLetteredKey{name: "spent", attempts: 5, failed: old},
		deadLetteredKey{name: "cooling", attempts: 5, failed: now.Add(-time.Minute)},
		deadLetteredKey{name: "queued", attempts: 5, failed: old},
		deadLetteredKey{name: "first", attempts: 5, failed: old},
		deadLetteredKey{name: "once", attempts: 6, failed: old},
		deadLetteredKey{name: "over the run limit", attempts: 5, failed: old},
	}}
	if err := q.Interface.Queue(t.Context(), "queued", workqueue.Options{}); err != nil {
		t.Fatal(err)
	}

	var buf bytes.Buffer
	ctx := clog.WithLogger(t.Context(), clog.New(slog.NewJSONHandler(&buf, nil)))
	if _, _, _, err := drain(ctx, q, nil, lim); err != nil {
		t.Fatalf("drain: got = %v, want = nil", err)
	}

	type line struct {
		Key      string `json:"key"`
		Attempts int    `json:"attempts"`
		Requeues int    `json:"requeues"`
		Action   string `json:"action"`
		Reason   string `json:"reason"`
	}
	var got []line
	for raw := range bytes.SplitSeq(bytes.TrimSpace(buf.Bytes()), []byte("\n")) {
		var fields map[string]any
		if err := json.Unmarshal(raw, &fields); err != nil {
			t.Fatalf("log line %q: %v", raw, err)
		}
		if _, ok := fields["action"]; !ok {
			continue
		}
		var ln line
		if err := json.Unmarshal(raw, &ln); err != nil {
			t.Fatalf("log line %q: %v", raw, err)
		}
		if ln.Key == "cooling" {
			// The reason carries the time the key becomes eligible.
			ln.Reason = ln.Reason[:len("cooling off")]
		}
		got = append(got, ln)
	}
	want := []line{
		{Key: "immediate", Attempts: 1, Requeues: 0, Action: "skip", Reason: "attempts below minimum"},
		{Key: "spent", Attempts: 5, Requeues: 2, Action: "skip", Reason: "requeue budget spent"},
		{Key: "cooling", Attempts: 5, Requeues: 0, Action: "skip", Reason: "cooling off"},
		{Key: "queued", Attempts: 5, Requeues: 0, Action: "skip", Reason: "status is QUEUED"},
		{Key: "first", Attempts: 5, Requeues: 1, Action: "requeue", Reason: "eligible"},
		{Key: "once", Attempts: 6, Requeues: 2, Action: "requeue", Reason: "eligible"},
		{Key: "over the run limit", Attempts: 5, Requeues: 0, Action: "skip", Reason: "this run reached its limit of 2 keys"},
	}
	if diff := cmp.Diff(want, got); diff != "" {
		t.Errorf("decision lines (-want +got):\n%s", diff)
	}
}

// ledgerFixture returns the ledger of an empty fake queue bucket.
func ledgerFixture(t *testing.T) (*requeueledger.Ledger, *storage.BucketHandle) {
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
	return requeueledger.New(bucket), bucket
}

// spend records n requeues of key.
func spend(t *testing.T, l *requeueledger.Ledger, key string, n int) {
	t.Helper()
	var entry requeueledger.Entry
	for range n {
		var err error
		if entry, err = l.Spend(t.Context(), key, entry); err != nil {
			t.Fatalf("Spend(%q): got = %v, want = nil", key, err)
		}
	}
}

// requeues reads the requeues recorded for key.
func requeues(t *testing.T, l *requeueledger.Ledger, key string) int {
	t.Helper()
	entry, err := l.Get(t.Context(), key)
	if err != nil {
		t.Fatalf("Get(%q): got = %v, want = nil", key, err)
	}
	return entry.Requeues
}

func queuedKeys(q *deadLetterQueue) []string {
	var keys []string
	for _, call := range q.queued {
		keys = append(keys, call.key)
	}
	return keys
}

// faultyLedger is a ledger whose reads or writes go wrong.
type faultyLedger struct {
	ledger
	listErr  error
	spendErr error
	resetErr error
	// stale, when set, is what List returns in place of the stored entries.
	stale map[string]requeueledger.Entry
}

func (l faultyLedger) List(ctx context.Context) (map[string]requeueledger.Entry, error) {
	if l.listErr != nil {
		return nil, l.listErr
	}
	if l.stale != nil {
		return l.stale, nil
	}
	return l.ledger.List(ctx)
}

func (l faultyLedger) Reset(ctx context.Context, key string, seen requeueledger.Entry) error {
	if l.resetErr != nil {
		return l.resetErr
	}
	return l.ledger.Reset(ctx, key, seen)
}

func (l faultyLedger) Spend(ctx context.Context, key string, seen requeueledger.Entry) (requeueledger.Entry, error) {
	if l.spendErr != nil {
		return requeueledger.Entry{}, l.spendErr
	}
	return l.ledger.Spend(ctx, key, seen)
}
