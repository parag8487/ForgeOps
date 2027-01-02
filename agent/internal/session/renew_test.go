// SPDX-License-Identifier: Apache-2.0
package session

import (
	"context"
	"encoding/json"
	"errors"
	"strings"
	"testing"
	"time"

	"github.com/parag8487/ForgeOps/agent/internal/connection"
	"github.com/parag8487/ForgeOps/agent/internal/identity"
)

// certified gives the harness a credential with a real certificate that lives for a day from now.
func certified(t *testing.T, harness *serveHarness, ca *testCA) Credentials {
	t.Helper()
	pair, err := identity.NewKeyPair()
	if err != nil {
		t.Fatal(err)
	}
	csr, err := identity.BuildCSR(pair, pairingCSRCommonName)
	if err != nil {
		t.Fatal(err)
	}
	creds := harness.creds
	creds.ClientCert, _ = ca.sign(t, csr, creds.DeviceID)
	creds.ClientKey, creds.CABundle = pair.KeyPEM, ca.pem
	if err := harness.store.Save(t.Context(), creds); err != nil {
		t.Fatal(err)
	}
	return creds
}

func at(harness *serveHarness, moment time.Time) {
	harness.now.mu.Lock()
	harness.now.at = moment
	harness.now.mu.Unlock()
}

// beatOnce lets one heartbeat go out and returns it.
func beatOnce(t *testing.T, harness *serveHarness) (connection.Request, map[string]any) {
	t.Helper()
	before := len(harness.transport.frames("session.heartbeat"))
	harness.ticker.fire(harness.now.now())
	waitFor(t, func() bool { return len(harness.transport.frames("session.heartbeat")) > before })
	frame := harness.transport.frames("session.heartbeat")[before]
	var params map[string]any
	if err := json.Unmarshal(frame.Params, &params); err != nil {
		t.Fatal(err)
	}
	return frame, params
}

func serving(t *testing.T, harness *serveHarness) {
	t.Helper()
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error, 1)
	go func() { done <- harness.manager.Serve(ctx) }()
	t.Cleanup(func() { cancel(); <-done })
	waitFor(t, func() bool { return len(harness.transport.frames("session.connect")) > 0 })
}

func TestACertificateIsRenewedLongBeforeItEnds(t *testing.T) {
	harness, ca := newServeHarness(t, newFakeTransport(okConnect())), newTestCA(t)
	before := certified(t, harness, ca)
	at(harness, time.Now().Add(time.Hour))
	serving(t, harness)

	// Young enough: an ordinary heartbeat, which nobody answers.
	if frame, params := beatOnce(t, harness); frame.ID != nil || params["csr"] != nil {
		t.Fatal("a young certificate was renewed")
	}
	at(harness, time.Now().Add(7*time.Hour))
	frame, params := beatOnce(t, harness)
	if frame.ID == nil || params["csr"] == nil {
		t.Fatal("nothing was asked for after a quarter of its life")
	}
	// Asked once. The next heartbeat does not ask again while the answer is on its way.
	if again, _ := beatOnce(t, harness); again.ID != nil {
		t.Error("it asked twice")
	}

	next, _ := ca.sign(t, []byte(params["csr"].(string)), before.DeviceID)
	harness.transport.push(mustJSON(connection.Response{JSONRPC: "2.0", ID: frame.ID, Result: mustJSON(map[string]any{
		"certificate": map[string]any{"rotated": true, "client_cert": string(next), "ca_bundle": string(ca.pem)},
	})}))
	waitFor(t, func() bool {
		kept, err := harness.store.Load(t.Context())
		return err == nil && string(kept.ClientCert) == string(next)
	})
	kept, _ := harness.store.Load(t.Context())
	if string(kept.ClientKey) == string(before.ClientKey) {
		t.Error("the key stayed the same, so a stolen one would be good for ever")
	}
	if string(kept.DeviceToken) != string(before.DeviceToken) || kept.WorkspaceRoot != before.WorkspaceRoot {
		t.Error("something else of the credential was lost")
	}
}

func TestACertificateThatDoesNotFitIsNotKept(t *testing.T) {
	for name, certificate := range map[string]func(t *testing.T, ca *testCA, csr string) map[string]any{
		"refused": func(*testing.T, *testCA, string) map[string]any {
			return map[string]any{"rotated": false, "reason": "device is revoked"}
		},
		"of another key": func(t *testing.T, ca *testCA, _ string) map[string]any {
			pair, _ := identity.NewKeyPair()
			csr, _ := identity.BuildCSR(pair, pairingCSRCommonName)
			cert, _ := ca.sign(t, csr, testDeviceID)
			return map[string]any{"rotated": true, "client_cert": string(cert)}
		},
	} {
		t.Run(name, func(t *testing.T) {
			harness, ca := newServeHarness(t, newFakeTransport(okConnect())), newTestCA(t)
			before := certified(t, harness, ca)
			at(harness, time.Now().Add(7*time.Hour))
			serving(t, harness)
			frame, params := beatOnce(t, harness)
			harness.transport.push(mustJSON(connection.Response{JSONRPC: "2.0", ID: frame.ID, Result: mustJSON(
				map[string]any{"certificate": certificate(t, ca, params["csr"].(string))})}))
			// It is tried again with the next heartbeat, which shows that the answer was read.
			waitFor(t, func() bool { again, _ := beatOnce(t, harness); return again.ID != nil })
			kept, _ := harness.store.Load(t.Context())
			if string(kept.ClientCert) != string(before.ClientCert) || string(kept.ClientKey) != string(before.ClientKey) {
				t.Error("the working certificate was replaced")
			}
		})
	}
}

func TestACertificateThatRanOutSaysWhatToDo(t *testing.T) {
	harness, ca := newServeHarness(t, newFakeTransport(okConnect())), newTestCA(t)
	certified(t, harness, ca)
	at(harness, time.Now().Add(25*time.Hour))
	err := harness.manager.Serve(t.Context())
	if !errors.Is(err, ErrExpired) || !strings.Contains(err.Error(), "the command that ForgeOps shows") {
		t.Fatalf("it said %v", err)
	}
	if harness.transport.dialed != 0 {
		t.Error("it knocked at the server all the same")
	}
}
