/*
Copyright 2026 Chainguard, Inc.
SPDX-License-Identifier: Apache-2.0
*/

package enqueue

import (
	"context"
	"errors"
	"fmt"
	"testing"

	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
)

func TestToStatusKeepsContextCodes(t *testing.T) {
	for _, tc := range []struct {
		name string
		err  error
		want codes.Code
	}{{
		name: "a status error",
		err:  fmt.Errorf("enqueuing: %w", status.Error(codes.InvalidArgument, "bad key")),
		want: codes.InvalidArgument,
	}, {
		name: "a canceled call",
		err:  fmt.Errorf("listing: %w", context.Canceled),
		want: codes.Canceled,
	}, {
		name: "an expired call",
		err:  fmt.Errorf("listing: %w", context.DeadlineExceeded),
		want: codes.DeadlineExceeded,
	}, {
		name: "any other error",
		err:  errors.New("storage broke"),
		want: codes.Internal,
	}} {
		t.Run(tc.name, func(t *testing.T) {
			if got := status.Code(toStatus(tc.err)); got != tc.want {
				t.Errorf("code: got = %v, want = %v", got, tc.want)
			}
		})
	}
}
