// SPDX-License-Identifier: Apache-2.0
package app

import (
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/json"
	"encoding/pem"
	"errors"
	"io"
	"math/big"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/parag8487/ForgeOps/agent/internal/executor"
	"github.com/parag8487/ForgeOps/agent/internal/session"
)

// pairingServer gives a credential for project-456 to whoever shows the code GOODCD.
func pairingServer(t *testing.T) *httptest.Server {
	t.Helper()
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	ca := &x509.Certificate{SerialNumber: big.NewInt(1), Subject: pkix.Name{CommonName: "test"}, NotBefore: time.Now().Add(-time.Hour),
		NotAfter: time.Now().Add(48 * time.Hour), IsCA: true, BasicConstraintsValid: true, KeyUsage: x509.KeyUsageCertSign}
	der, err := x509.CreateCertificate(rand.Reader, ca, ca, &key.PublicKey, key)
	if err != nil {
		t.Fatal(err)
	}
	armour := func(der []byte) string {
		return string(pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: der}))
	}
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var asked map[string]string
		_ = json.NewDecoder(r.Body).Decode(&asked)
		if !strings.HasSuffix(r.URL.Path, "/pair/exchange") || asked["code"] != "GOODCD" {
			w.WriteHeader(http.StatusUnauthorized)
			return
		}
		block, _ := pem.Decode([]byte(asked["csr"]))
		csr, _ := x509.ParseCertificateRequest(block.Bytes)
		until := time.Now().Add(24 * time.Hour)
		leaf, _ := x509.CreateCertificate(rand.Reader, &x509.Certificate{SerialNumber: big.NewInt(2), NotBefore: time.Now().Add(-time.Minute),
			NotAfter: until, Subject: pkix.Name{CommonName: "device-456"}}, ca, csr.PublicKey, key)
		w.WriteHeader(http.StatusCreated)
		_ = json.NewEncoder(w).Encode(map[string]any{
			"device_id": "8f14e45f-ceea-467a-9c67-2c4d5b1a0f31", "project_id": "project-456",
			"device_token": strings.Repeat("ab", 32), "envelope_key": strings.Repeat("cd", 32), "csr_spki_sha256": asked["fingerprint"],
			"client_cert": armour(leaf), "ca_bundle": armour(der), "cert_serial": "0a", "cert_fingerprint": "sha256:" + strings.Repeat("ef", 32),
			"cert_not_after": until.UTC().Format(time.RFC3339), "renew_after": until.UTC().Format(time.RFC3339),
		})
	}))
	t.Cleanup(server.Close)
	return server
}

// theMover is an agent that serves project-123 and was paired at `server`.
func theMover(t *testing.T, server string, more map[string]string) (*mover, *session.FileStore) {
	t.Helper()
	env := map[string]string{"AGENT_BACKEND_WSS_URL": "ws://127.0.0.1:1/api/v1/ws/agent"}
	for k, v := range more {
		env[k] = v
	}
	app := connectApp(t, env)
	store, err := app.CredentialStore()
	if err != nil {
		t.Fatal(err)
	}
	if err := store.Save(t.Context(), session.Credentials{DeviceID: "device-123", ProjectID: "project-123",
		DeviceToken: []byte("token-123"), BackendURL: server}); err != nil {
		t.Fatal(err)
	}
	return &mover{app: app, store: store, held: app.hold(store)}, store
}

func TestAnAgentIsHandedOverToAnotherProject(t *testing.T) {
	m, store := theMover(t, pairingServer(t).URL, nil)
	folder := filepath.Join(t.TempDir(), "shop")
	if err := m.MoveTo(t.Context(), executor.Move{ProjectID: "project-456", Folder: folder, Code: "GOODCD"}); err != nil {
		t.Fatal(err)
	}
	kept, err := store.Load(t.Context())
	if err != nil || kept.ProjectID != "project-456" || kept.WorkspaceRoot != folder || kept.BackendURL == "" {
		t.Fatalf("kept is %q in %q from %q, %v", kept.ProjectID, kept.WorkspaceRoot, kept.BackendURL, err)
	}
	if m.app.cfg.Executor.WorkspaceRoot != folder {
		t.Error("the next session works in the folder of the earlier project")
	}
	// The server revokes the earlier certificate now, and a revoked session wipes. It must not wipe what is new.
	if err := m.held.Wipe(t.Context()); err != nil {
		t.Fatal(err)
	}
	if still, err := store.Load(t.Context()); err != nil || still.ProjectID != "project-456" {
		t.Fatalf("the new connection was wiped with the earlier one: %v", err)
	}
}

func TestNothingChangesWhenAHandOverIsRefused(t *testing.T) {
	server := pairingServer(t).URL
	good := filepath.Join(t.TempDir(), "shop")
	for name, one := range map[string]struct {
		move executor.Move
		env  map[string]string
		says string
	}{
		"a code that does not work": {executor.Move{ProjectID: "project-456", Folder: good, Code: "WRONGC"}, nil, "code"},
		"a folder of keys":          {executor.Move{ProjectID: "project-456", Folder: `/home/me/.ssh`, Code: "GOODCD"}, nil, "keys"},
		"a whole disk":              {executor.Move{ProjectID: "project-456", Folder: `C:\`, Code: "GOODCD"}, nil, "whole disk"},
		"a code for another one":    {executor.Move{ProjectID: "project-789", Folder: good, Code: "GOODCD"}, nil, "another project"},
		"a computer that stays": {executor.Move{ProjectID: "project-456", Folder: good, Code: "GOODCD"},
			map[string]string{"AGENT_STAY_WITH_PROJECT": "true"}, "set to stay"},
	} {
		t.Run(name, func(t *testing.T) {
			m, store := theMover(t, server, one.env)
			err := m.MoveTo(t.Context(), one.move)
			if err == nil || !strings.Contains(err.Error(), one.says) {
				t.Errorf("it said %v", err)
			}
			kept, err := store.Load(t.Context())
			if err != nil || kept.ProjectID != "project-123" || string(kept.DeviceToken) != "token-123" || m.held.released.Load() {
				t.Errorf("the connection it had is gone: %q, %v", kept.ProjectID, err)
			}
		})
	}
}

func TestOneAgentRunsAndASecondOneIsNotNeeded(t *testing.T) {
	first := connectApp(t, nil)
	if err := first.beAlone(t.Context(), false); err != nil {
		t.Fatal(err)
	}
	second := connectApp(t, map[string]string{"AGENT_STATE_DIR": first.cfg.Session.StateDir})
	if err := second.beAlone(t.Context(), false); !errors.Is(err, errRunsAlready) {
		t.Fatalf("a second one started beside the first: %v", err)
	}
	// One that connects asks the first to leave. That one looks every second.
	left := make(chan error, 1)
	go func() {
		err := first.makeWay(t.Context())
		_ = first.letGo()
		left <- err
	}()
	if err := second.beAlone(t.Context(), true); err != nil {
		t.Fatal(err)
	}
	if err := <-left; !errors.Is(err, errAnotherOne) {
		t.Errorf("the first one left with %v", err)
	}
}

func TestAnAgentThatStartsWithTheComputerKnowsItsServer(t *testing.T) {
	app := connectApp(t, nil)
	store, err := app.CredentialStore()
	if err != nil {
		t.Fatal(err)
	}
	if err := store.Save(t.Context(), session.Credentials{DeviceID: "d", DeviceToken: []byte("t"), BackendURL: "ws://localhost:18000/x"}); err != nil {
		t.Fatal(err)
	}
	if app.rememberBackend(store); app.cfg.BackendWSSURL != "ws://localhost:18000/x" {
		t.Errorf("it knows %q", app.cfg.BackendWSSURL)
	}
}

func TestPairingMakesTheEarlierAgentLeave(t *testing.T) {
	earlier := connectApp(t, nil)
	if err := earlier.beAlone(t.Context(), false); err != nil {
		t.Fatal(err)
	}
	left := make(chan error, 1)
	go func() {
		err := earlier.makeWay(t.Context())
		_ = earlier.letGo()
		left <- err
	}()
	// A code that does not work changes nothing, and the agent that runs goes on.
	server := pairingServer(t).URL
	again := func() *App { return connectApp(t, map[string]string{"AGENT_STATE_DIR": earlier.cfg.Session.StateDir}) }
	pair := func(code string) error {
		cmd := newPairCmd(again())
		cmd.SetArgs([]string{"--code", code, "--backend", strings.Replace(server, "http", "ws", 1) + "/api/v1/ws/agent"})
		cmd.SetOut(io.Discard)
		cmd.SetErr(io.Discard)
		return cmd.ExecuteContext(t.Context())
	}
	if err := pair("WRONGC"); err == nil {
		t.Fatal("a wrong code was taken")
	}
	select {
	case <-left:
		t.Fatal("the agent that runs was ended by a wrong code")
	default:
	}
	if err := pair("GOODCD"); err != nil {
		t.Fatal(err)
	}
	if err := <-left; !errors.Is(err, errAnotherOne) {
		t.Errorf("the earlier one left with %v", err)
	}
	// The `run` that comes next serves the new project, and does not find that one runs already.
	next := again()
	if err := next.beAlone(t.Context(), false); err != nil {
		t.Errorf("the next run: %v", err)
	}
	_ = next.letGo()
}
