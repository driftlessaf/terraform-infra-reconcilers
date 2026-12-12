/*
Copyright 2026 Chainguard, Inc.
SPDX-License-Identifier: Apache-2.0
*/

package requeueledger

import (
	"errors"
	"math"
	"time"
)

// Policy limits which dead letters are requeued. It is decoded with the
// REENQUEUE_ environment prefix. A zero field sets no limit, and the zero
// Policy allows every dead letter.
type Policy struct {
	// MinAttempts requeues only dead letters with at least this many attempts.
	// Set it to the queue's retry limit to leave a key that was dead-lettered
	// without using its retries to a person.
	MinAttempts int `env:"MIN_ATTEMPTS"`
	// MaxRequeues is how many times a key is requeued before it completes.
	MaxRequeues int `env:"MAX_REQUEUES"`
	// Cooloff is the wait after a key was dead-lettered, doubled for each
	// requeue it has spent. Requeues are counted only under MaxRequeues;
	// without it the wait never grows.
	Cooloff time.Duration `env:"COOLOFF"`
	// MaxAge leaves dead letters older than this alone.
	MaxAge time.Duration `env:"MAX_AGE"`
}

// Validate refuses a policy with a negative limit, and one whose longest
// cool-off reaches MaxAge: its last requeue could never happen.
func (p Policy) Validate() error {
	if p.MinAttempts < 0 || p.MaxRequeues < 0 || p.Cooloff < 0 || p.MaxAge < 0 {
		return errors.New("REENQUEUE_MIN_ATTEMPTS, MAX_REQUEUES, COOLOFF and MAX_AGE must not be negative")
	}
	if p.MaxAge > 0 && p.wait(max(p.MaxRequeues-1, 0)) >= p.MaxAge {
		return errors.New("REENQUEUE_COOLOFF, doubled for each requeue in REENQUEUE_MAX_REQUEUES, must stay below REENQUEUE_MAX_AGE")
	}
	return nil
}

// Budgeted reports whether the policy counts requeues, and so needs a Ledger.
func (p Policy) Budgeted() bool { return p.MaxRequeues > 0 }

// Reason is why a dead letter is or is not requeued.
type Reason string

const (
	// Eligible dead letters may be requeued.
	Eligible Reason = "eligible"
	// BelowMinAttempts dead letters did not use the retries the policy asks for.
	BelowMinAttempts Reason = "attempts below minimum"
	// BudgetSpent keys have used every requeue the policy allows.
	BudgetSpent Reason = "requeue budget spent"
	// CoolingOff dead letters become eligible at Decision.EligibleAt.
	CoolingOff Reason = "cooling off"
	// TooOld dead letters are older than the policy's MaxAge.
	TooOld Reason = "older than max age"
	// NoFailedTime dead letters cannot be timed, so a policy with Cooloff or
	// MaxAge leaves them alone.
	NoFailedTime Reason = "no failed time"
)

// Decision is the outcome of Policy.Check.
type Decision struct {
	Reason Reason
	// EligibleAt is set when Reason is CoolingOff.
	EligibleAt time.Time
}

// Requeue reports whether the dead letter may be requeued.
func (d Decision) Requeue() bool { return d.Reason == Eligible }

// Check decides whether a dead letter may be requeued at now. attempts and
// failed come from the dead letter; requeues is the key's Entry.Requeues, or
// zero when the policy is not Budgeted.
func (p Policy) Check(attempts int, failed time.Time, requeues int, now time.Time) Decision {
	if attempts < p.MinAttempts {
		return Decision{Reason: BelowMinAttempts}
	}
	if p.Budgeted() && requeues >= p.MaxRequeues {
		return Decision{Reason: BudgetSpent}
	}
	if p.Cooloff == 0 && p.MaxAge == 0 {
		return Decision{Reason: Eligible}
	}
	if failed.IsZero() {
		return Decision{Reason: NoFailedTime}
	}
	if p.MaxAge > 0 && now.Sub(failed) > p.MaxAge {
		return Decision{Reason: TooOld}
	}
	if at := failed.Add(p.wait(requeues)); now.Before(at) {
		return Decision{Reason: CoolingOff, EligibleAt: at}
	}
	return Decision{Reason: Eligible}
}

// wait is Cooloff doubled requeues times, held at the largest Duration.
func (p Policy) wait(requeues int) time.Duration {
	if p.Cooloff <= 0 {
		return 0
	}
	if requeues >= 63 || p.Cooloff > math.MaxInt64>>requeues {
		return math.MaxInt64
	}
	return p.Cooloff << requeues
}
