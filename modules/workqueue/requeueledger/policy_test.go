/*
Copyright 2026 Chainguard, Inc.
SPDX-License-Identifier: Apache-2.0
*/

package requeueledger

import (
	"math"
	"testing"
	"time"
)

func TestCheck(t *testing.T) {
	now := time.Date(2026, 3, 1, 12, 0, 0, 0, time.UTC)
	ago := func(d time.Duration) time.Time { return now.Add(-d) }

	for _, tc := range []struct {
		name     string
		policy   Policy
		attempts int
		failed   time.Time
		requeues int
		want     Decision
	}{
		{name: "zero policy", want: Decision{Reason: Eligible}},
		{name: "zero policy ignores the count", requeues: 1000, want: Decision{Reason: Eligible}},
		{name: "zero policy ignores age", failed: ago(100 * 365 * 24 * time.Hour), want: Decision{Reason: Eligible}},

		{name: "below min attempts", policy: Policy{MinAttempts: 5}, attempts: 4, want: Decision{Reason: BelowMinAttempts}},
		{name: "at min attempts", policy: Policy{MinAttempts: 5}, attempts: 5, want: Decision{Reason: Eligible}},

		{name: "budget left", policy: Policy{MaxRequeues: 3}, requeues: 2, want: Decision{Reason: Eligible}},
		{name: "budget spent", policy: Policy{MaxRequeues: 3}, requeues: 3, want: Decision{Reason: BudgetSpent}},
		{name: "budget overspent", policy: Policy{MaxRequeues: 3}, requeues: 4, want: Decision{Reason: BudgetSpent}},

		{name: "cooling off", policy: Policy{Cooloff: time.Hour}, failed: ago(59 * time.Minute),
			want: Decision{Reason: CoolingOff, EligibleAt: now.Add(time.Minute)}},
		{name: "cooled off", policy: Policy{Cooloff: time.Hour}, failed: ago(time.Hour), want: Decision{Reason: Eligible}},
		{name: "cooloff doubles once", policy: Policy{Cooloff: time.Hour}, failed: ago(time.Hour), requeues: 1,
			want: Decision{Reason: CoolingOff, EligibleAt: now.Add(time.Hour)}},
		{name: "cooloff doubles twice", policy: Policy{Cooloff: time.Hour}, failed: ago(3 * time.Hour), requeues: 2,
			want: Decision{Reason: CoolingOff, EligibleAt: now.Add(time.Hour)}},
		{name: "doubled cooloff passed", policy: Policy{Cooloff: time.Hour}, failed: ago(4 * time.Hour), requeues: 2, want: Decision{Reason: Eligible}},
		{name: "cooloff without a failed time", policy: Policy{Cooloff: time.Hour}, want: Decision{Reason: NoFailedTime}},

		{name: "within max age", policy: Policy{MaxAge: 24 * time.Hour}, failed: ago(24 * time.Hour), want: Decision{Reason: Eligible}},
		{name: "past max age", policy: Policy{MaxAge: 24 * time.Hour}, failed: ago(24*time.Hour + time.Second), want: Decision{Reason: TooOld}},
		{name: "max age without a failed time", policy: Policy{MaxAge: 24 * time.Hour}, want: Decision{Reason: NoFailedTime}},

		// The cheapest standing reason is reported first.
		{name: "min attempts before budget", policy: Policy{MinAttempts: 5, MaxRequeues: 1}, attempts: 1, requeues: 1,
			want: Decision{Reason: BelowMinAttempts}},
		{name: "budget before cooloff", policy: Policy{MaxRequeues: 1, Cooloff: time.Hour}, failed: ago(time.Minute), requeues: 1,
			want: Decision{Reason: BudgetSpent}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			got := tc.policy.Check(tc.attempts, tc.failed, tc.requeues, now)
			if got != tc.want {
				t.Errorf("Check: got = %+v, want = %+v", got, tc.want)
			}
			if got.Requeue() != (tc.want.Reason == Eligible) {
				t.Errorf("Requeue: got = %v, want = %v", got.Requeue(), tc.want.Reason == Eligible)
			}
		})
	}
}

func TestWaitSaturates(t *testing.T) {
	p := Policy{Cooloff: time.Hour}
	for _, requeues := range []int{40, 62, 63, 64, 1000} {
		if got := p.wait(requeues); got != math.MaxInt64 {
			t.Errorf("wait(%d): got = %v, want the largest Duration", requeues, got)
		}
	}
	if got, want := p.wait(10), 1024*time.Hour; got != want {
		t.Errorf("wait(10): got = %v, want = %v", got, want)
	}
}

func TestValidate(t *testing.T) {
	for _, tc := range []struct {
		name    string
		policy  Policy
		wantErr bool
	}{
		{name: "zero"},
		{name: "every limit", policy: Policy{MinAttempts: 5, MaxRequeues: 3, Cooloff: time.Hour, MaxAge: 168 * time.Hour}},
		{name: "negative min attempts", policy: Policy{MinAttempts: -1}, wantErr: true},
		{name: "negative max requeues", policy: Policy{MaxRequeues: -1}, wantErr: true},
		{name: "negative cooloff", policy: Policy{Cooloff: -time.Second}, wantErr: true},
		{name: "negative max age", policy: Policy{MaxAge: -time.Second}, wantErr: true},
		{name: "cooloff reaches max age", policy: Policy{Cooloff: time.Hour, MaxAge: time.Hour}, wantErr: true},
		// The third requeue waits 4h, which a 4h max age never allows.
		{name: "last cooloff reaches max age", policy: Policy{MaxRequeues: 3, Cooloff: time.Hour, MaxAge: 4 * time.Hour}, wantErr: true},
		{name: "last cooloff below max age", policy: Policy{MaxRequeues: 3, Cooloff: time.Hour, MaxAge: 5 * time.Hour}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			if err := tc.policy.Validate(); (err != nil) != tc.wantErr {
				t.Errorf("Validate: got = %v, want error = %v", err, tc.wantErr)
			}
			if got, want := tc.policy.Budgeted(), tc.policy.MaxRequeues > 0; got != want {
				t.Errorf("Budgeted: got = %v, want = %v", got, want)
			}
		})
	}
}
