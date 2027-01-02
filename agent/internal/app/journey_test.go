// SPDX-License-Identifier: Apache-2.0
package app

import (
	"bytes"
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"encoding/pem"
	"fmt"
	"math/big"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/coder/websocket"

	"github.com/parag8487/ForgeOps/agent/internal/envelope"
)

// A whole first day of an agent, on whatever system this runs: paired with a code, the files sent, an order carried out, the
// certificate renewed, and the computer handed over to another project. Nothing of the connection is played: there are two real
// servers, one of which asks for the certificate that the other gave out. Windows, macOS and Linux differ in exactly the things
// this goes through, which are the store of keys, paths, TLS and the lock.
//
// What it is for: "unauthenticated". In October of 2026 agents on other computers were refused with it, each time because one
// of these steps used another address, another certificate or another encoding than the one before.

const theToken = "ab"

type playedServer struct {
	t      *testing.T
	ca     *x509.Certificate
	caKey  *ecdsa.PrivateKey
	caPEM  string
	secure *httptest.Server
	plain  *httptest.Server
	// rules are those of this repository, as the server packs them. The agent decides about every order by them.
	rules  []byte
	digest string

	mu sync.Mutex
	// said is what happened, in order.
	said []string
	// fingerprint is the serial of the certificate each device has to show now.
	serial map[string]string
	live   map[string]*websocket.Conn
	count  int64
}

func newPlayedServer(t *testing.T) *playedServer {
	t.Helper()
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	s := &playedServer{t: t, caKey: key, serial: map[string]string{}, live: map[string]*websocket.Conn{}}
	s.ca = &x509.Certificate{SerialNumber: big.NewInt(1), Subject: pkix.Name{CommonName: "played"}, NotBefore: time.Now().Add(-240 * time.Hour),
		NotAfter: time.Now().Add(240 * time.Hour), IsCA: true, BasicConstraintsValid: true, KeyUsage: x509.KeyUsageCertSign}
	der, err := x509.CreateCertificate(rand.Reader, s.ca, s.ca, &key.PublicKey, key)
	if err != nil {
		t.Fatal(err)
	}
	s.caPEM = armoured("CERTIFICATE", der)
	s.rules, s.digest = packed(t, nil)
	pool := x509.NewCertPool()
	pool.AppendCertsFromPEM([]byte(s.caPEM))

	// The door for connected agents. It is certified by the same authority, for the name "localhost", as the real one is.
	own, _ := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	leaf, err := x509.CreateCertificate(rand.Reader, &x509.Certificate{SerialNumber: big.NewInt(2), NotBefore: time.Now().Add(-time.Hour),
		NotAfter: time.Now().Add(time.Hour), DNSNames: []string{"localhost"}, IPAddresses: []net.IP{net.ParseIP("127.0.0.1")}}, s.ca, &own.PublicKey, key)
	if err != nil {
		t.Fatal(err)
	}
	s.secure = httptest.NewUnstartedServer(http.HandlerFunc(s.forAgents))
	s.secure.TLS = &tls.Config{MinVersion: tls.VersionTLS13, ClientAuth: tls.RequireAndVerifyClientCert, ClientCAs: pool,
		Certificates: []tls.Certificate{{Certificate: [][]byte{leaf}, PrivateKey: own}}}
	s.secure.StartTLS()
	s.plain = httptest.NewServer(http.HandlerFunc(s.pairing))
	t.Cleanup(func() { s.secure.CloseClientConnections(); s.secure.Close(); s.plain.Close() })
	return s
}

func armoured(kind string, der []byte) string {
	return string(pem.EncodeToMemory(&pem.Block{Type: kind, Bytes: der}))
}

func (s *playedServer) note(format string, args ...any) {
	s.mu.Lock()
	s.said = append(s.said, fmt.Sprintf(format, args...))
	s.mu.Unlock()
}

func (s *playedServer) heard(what string) int {
	s.mu.Lock()
	defer s.mu.Unlock()
	n := 0
	for _, one := range s.said {
		if strings.HasPrefix(one, what) {
			n++
		}
	}
	return n
}

func (s *playedServer) waitFor(what string, times int) {
	s.t.Helper()
	for until := time.Now().Add(30 * time.Second); time.Now().Before(until); time.Sleep(20 * time.Millisecond) {
		if s.heard(what) >= times {
			return
		}
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	s.t.Fatalf("%q did not happen %d time(s). What happened:\n  %s", what, times, strings.Join(s.said, "\n  "))
}

// certify signs a request. `age` is how old the certificate is already.
func (s *playedServer) certify(csrPEM, device string, age time.Duration) string {
	block, _ := pem.Decode([]byte(csrPEM))
	csr, err := x509.ParseCertificateRequest(block.Bytes)
	if err != nil {
		s.t.Error(err)
		return ""
	}
	s.mu.Lock()
	s.count++
	serial := big.NewInt(100 + s.count)
	s.serial[device] = serial.String()
	s.mu.Unlock()
	born := time.Now().Add(-age)
	der, err := x509.CreateCertificate(rand.Reader, &x509.Certificate{SerialNumber: serial, Subject: pkix.Name{CommonName: device},
		NotBefore: born.Add(-time.Minute), NotAfter: born.Add(100 * time.Hour), KeyUsage: x509.KeyUsageDigitalSignature,
		ExtKeyUsage: []x509.ExtKeyUsage{x509.ExtKeyUsageClientAuth}}, s.ca, csr.PublicKey, s.caKey)
	if err != nil {
		s.t.Error(err)
	}
	return armoured("CERTIFICATE", der)
}

// pairing is the one door without a certificate. A code is "CODE" and the number of its project.
func (s *playedServer) pairing(w http.ResponseWriter, r *http.Request) {
	var asked map[string]string
	_ = json.NewDecoder(r.Body).Decode(&asked)
	n := strings.TrimPrefix(asked["code"], "CODE")
	if !strings.HasSuffix(r.URL.Path, "/agents/pair/exchange") || n == asked["code"] {
		s.note("refused at the door: %s", r.URL.Path)
		w.WriteHeader(http.StatusUnauthorized)
		return
	}
	device := "00000000-0000-4000-8000-00000000000" + n
	_, port, _ := net.SplitHostPort(s.secure.Listener.Addr().String())
	// Old enough to be renewed at the first sign of life.
	certificate := s.certify(asked["csr"], device, 50*time.Hour)
	w.WriteHeader(http.StatusCreated)
	_ = json.NewEncoder(w).Encode(map[string]any{
		"device_id": device, "project_id": "project-" + n, "device_token": strings.Repeat(theToken, 32), "envelope_key": strings.Repeat("cd", 32),
		"csr_spki_sha256": asked["fingerprint"], "client_cert": certificate, "ca_bundle": s.caPEM, "cert_serial": "0a",
		"cert_fingerprint": "sha256:" + strings.Repeat("ef", 32), "cert_not_after": time.Now().Add(50 * time.Hour).UTC().Format(time.RFC3339),
		"renew_after": time.Now().UTC().Format(time.RFC3339), "session_ws_url": "wss://localhost:" + port + "/api/v1/ws/agent",
		"policy_bundle": base64.StdEncoding.EncodeToString(s.rules), "policy_bundle_digest": s.digest,
	})
	s.note("paired %s", n)
}

// forAgents is the other door. Whoever comes shows the newest certificate of the device and its token.
func (s *playedServer) forAgents(w http.ResponseWriter, r *http.Request) {
	shown := r.TLS.PeerCertificates[0]
	device := shown.Subject.CommonName
	s.mu.Lock()
	right := s.serial[device] == shown.SerialNumber.String()
	s.mu.Unlock()
	if !right || r.Header.Get("Author"+"ization") != strings.Join([]string{"Bearer", strings.Repeat(theToken, 32)}, " ") {
		s.note("unauthenticated at %s", r.URL.Path)
		w.WriteHeader(http.StatusUnauthorized)
		return
	}
	n := device[len(device)-1:]
	if strings.HasSuffix(r.URL.Path, "/index") {
		if !strings.Contains(r.URL.Path, "/project-"+n+"/") {
			s.note("unauthenticated for another project")
			w.WriteHeader(http.StatusForbidden)
			return
		}
		var report bytes.Buffer
		_, _ = report.ReadFrom(r.Body)
		s.note("files of %s, main.go among them: %v", n, strings.Contains(report.String(), "main.go"))
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"files_indexed":1}`))
		return
	}
	conn, err := websocket.Accept(w, r, nil)
	if err != nil {
		return
	}
	conn.SetReadLimit(8 << 20)
	s.session(r.Context(), conn, device, n)
}

func (s *playedServer) session(ctx context.Context, conn *websocket.Conn, device, n string) {
	for {
		_, raw, err := conn.Read(ctx)
		if err != nil {
			return
		}
		var frame struct {
			ID     *string        `json:"id"`
			Method string         `json:"method"`
			Params map[string]any `json:"params"`
		}
		_ = json.Unmarshal(raw, &frame)
		answer := map[string]any{}
		switch frame.Method {
		case "session.connect":
			answer = map[string]any{"session_id": "s-" + n, "heartbeat_interval": 1, "heartbeat_timeout": 30, "seq_base": 0, "policy_bundle_digest": s.digest,
				"server_time": time.Now().UTC().Format(time.RFC3339Nano)}
			s.mu.Lock()
			s.live[n] = conn
			s.mu.Unlock()
			s.note("connected %s", n)
		case "session.heartbeat":
			if csr, asked := frame.Params["csr"].(string); asked {
				answer["certificate"] = map[string]any{"rotated": true, "client_cert": s.certify(csr, device, 0), "ca_bundle": s.caPEM}
				s.note("renewed %s", n)
			} else {
				s.note("alive %s", n)
			}
		case "command.result":
			s.note("done %s: %v", n, frame.Params["status"])
			if frame.Params["status"] == "serving" {
				// What the real server does in the same moment: the certificate for the earlier project ends.
				body, _ := json.Marshal(map[string]any{"jsonrpc": "2.0", "method": "agent.error",
					"params": map[string]any{"code": "device-revoked", "message": "handed over", "retryable": false}})
				_ = conn.Write(ctx, websocket.MessageText, body)
				_ = conn.Close(4403, "device-revoked")
				return
			}
		case "agent.error":
			s.note("error %s: %v", n, frame.Params)
		}
		if frame.ID != nil {
			body, _ := json.Marshal(map[string]any{"jsonrpc": "2.0", "id": *frame.ID, "result": answer})
			_ = conn.Write(ctx, websocket.MessageText, body)
		}
	}
}

// order sends a signed command to the agent of project n.
func (s *playedServer) order(n, operation string, args map[string]any) {
	s.t.Helper()
	s.mu.Lock()
	conn := s.live[n]
	s.count++
	seq := s.count
	s.mu.Unlock()
	key, _ := hex.DecodeString(strings.Repeat("cd", 32))
	encoded, _ := json.Marshal(args)
	nonce := make([]byte, 16)
	_, _ = rand.Read(nonce)
	one := envelope.Envelope{V: envelope.Version, CommandID: fmt.Sprintf("00000000-0000-4000-9000-%012d", seq),
		DeviceID: "00000000-0000-4000-8000-00000000000" + n, Operation: envelope.Operation(operation), Args: encoded,
		PolicyContext: envelope.PolicyContext{BundleDigest: s.digest, Decision: "allow"},
		Nonce:         hex.EncodeToString(nonce), Seq: seq, NotAfter: time.Now().Add(time.Minute).Unix()}
	signature, err := envelope.Sign(envelope.DomainPrefix, one, key)
	if err != nil {
		s.t.Fatal(err)
	}
	one.Signature = signature
	body, _ := json.Marshal(map[string]any{"jsonrpc": "2.0", "id": one.CommandID, "method": "command.execute", "params": one})
	if err := conn.Write(s.t.Context(), websocket.MessageText, body); err != nil {
		s.t.Fatal(err)
	}
}

func TestAWholeDayOnThisComputer(t *testing.T) {
	server := newPlayedServer(t)
	base := filepath.Join(t.TempDir(), "My Projects é") // as people call their folders
	first, second := filepath.Join(base, "first shop"), filepath.Join(base, "second shop")
	for _, folder := range []string{first, second} {
		if err := os.MkdirAll(folder, 0o750); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(folder, "main.go"), []byte("package main\n\nfunc main() {}\n"), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	store := "file"
	if os.Getenv("FORGEOPS_REAL_KEYCHAIN") == "1" {
		store = "auto" // the real one of this system, where nobody is asked for a password
	}
	pairAt := "ws" + strings.TrimPrefix(strings.Replace(server.plain.URL, "127.0.0.1", "localhost", 1), "http") + "/api/v1/ws/agent"
	app := connectApp(t, map[string]string{"AGENT_CREDENTIAL_STORE": store, "AGENT_WORKSPACE_ROOT": ""})
	ctx, stop := context.WithCancel(t.Context())
	var out bytes.Buffer
	cmd := newConnectCmd(app)
	cmd.SetOut(&out)
	cmd.SetErr(&out)
	cmd.SetContext(ctx)
	cmd.SetArgs([]string{"--code", "CODE1", "--backend", pairAt, "--workspace", first, "--replace"})
	ended := make(chan error, 1)
	go func() { ended <- cmd.Execute() }()
	t.Cleanup(func() {
		if kept, err := app.CredentialStore(); err == nil {
			_ = kept.Wipe(context.Background())
		}
	})

	server.waitFor("connected 1", 1)
	server.waitFor("files of 1, main.go among them: true", 1)
	server.waitFor("renewed 1", 1)
	// The new certificate is used from the next connection on, so the connection is broken.
	server.waitFor("alive 1", 1)
	server.mu.Lock()
	_ = server.live["1"].Close(websocket.StatusGoingAway, "the server was started again")
	server.mu.Unlock()
	server.waitFor("connected 1", 2)

	server.order("1", "scan.full", map[string]any{"project_id": "project-1"})
	server.waitFor("done 1", 1)
	server.waitFor("files of 1, main.go among them: true", 2)

	server.order("1", "project.serve", map[string]any{"project_id": "project-2", "folder": second, "pairing_code": "CODE2"})
	server.waitFor("done 1: serving", 1)
	server.waitFor("connected 2", 1)
	server.order("2", "scan.full", map[string]any{"project_id": "project-2"})
	server.waitFor("files of 2, main.go among them: true", 1)
	// And it stays. Something that was meant for the earlier connection ended the new one after a second and a half.
	server.waitFor("alive 2", 4)
	if n := server.heard("connected 2"); n != 1 {
		t.Errorf("it had to connect %d times for the second project", n)
	}

	stop()
	select {
	case err := <-ended:
		if err != nil {
			t.Errorf("it ended with %v\n%s", err, out.String())
		}
	case <-time.After(20 * time.Second):
		t.Error("it does not end")
	}
	for _, bad := range []string{"unauthenticated", "refused", "error"} {
		if server.heard(bad) > 0 {
			t.Errorf("%q happened:\n  %s", bad, strings.Join(server.said, "\n  "))
		}
	}
}
