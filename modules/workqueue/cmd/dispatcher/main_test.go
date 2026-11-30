/*
Copyright 2026 Chainguard, Inc.
SPDX-License-Identifier: Apache-2.0
*/

package main

import (
	"context"
	"net"
	"net/http"
	"testing"

	"chainguard.dev/driftlessaf/workqueue"
	"chainguard.dev/driftlessaf/workqueue/inmem"
)

func TestServe_ShutdownRefundsInFlightAttempt(t *testing.T) {
	const key = "shutdown-audit"
	queue := inmem.NewWorkQueue(1)
	if err := queue.Queue(t.Context(), key, workqueue.Options{Priority: 100}); err != nil {
		t.Fatal(err)
	}
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	shutdown, stop := context.WithCancel(t.Context())
	defer stop()
	started := make(chan struct{})
	serverDone := make(chan struct{})
	var serverErr error
	go func() {
		defer close(serverDone)
		serverErr = serve(shutdown, listener, queue, 1, 1, 1, func(ctx context.Context, _ string, _ workqueue.Options) error {
			close(started)
			<-ctx.Done()
			return ctx.Err()
		})
	}()
	caller, cancel := context.WithCancel(t.Context())
	defer cancel()
	request, err := http.NewRequestWithContext(caller, http.MethodPost, "http://"+listener.Addr().String(), nil)
	if err != nil {
		t.Fatal(err)
	}
	clientDone := make(chan struct{})
	var clientErr error
	go func() {
		defer close(clientDone)
		protocols := new(http.Protocols)
		protocols.SetUnencryptedHTTP2(true)
		client := &http.Client{Transport: &http.Transport{Protocols: protocols}}
		defer client.CloseIdleConnections()
		response, err := client.Do(request)
		if response != nil {
			if got := response.ProtoMajor; got != 2 {
				t.Errorf("HTTP version: got = %d, want = 2", got)
			}
			response.Body.Close()
		}
		clientErr = err
	}()
	t.Cleanup(func() {
		stop()
		cancel()
		<-serverDone
		<-clientDone
	})
	<-started
	stop()
	<-serverDone
	if serverErr != nil {
		t.Fatalf("serve: got = %v, want nil", serverErr)
	}
	state, err := queue.Get(t.Context(), key)
	if err != nil || state.GetStatus() != workqueue.KeyState_QUEUED || state.GetAttempts() != 0 || state.GetPriority() != 100 {
		t.Fatalf("state after server exit: got = (%v, %v), want queued at priority 100 with 0 attempts", state, err)
	}
	<-clientDone
	if clientErr != nil {
		t.Errorf("request: got = %v, want nil", clientErr)
	}
}
