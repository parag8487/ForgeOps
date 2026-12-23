// SPDX-License-Identifier: Apache-2.0
package app

import (
	"archive/tar"
	"bytes"
	"compress/gzip"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/parag8487/ForgeOps/agent/internal/executor"
	"github.com/parag8487/ForgeOps/agent/internal/policy"
	"github.com/parag8487/ForgeOps/agent/internal/session"
)

var _ executor.PolicySource = (*heldRules)(nil)

// packed is the bundle the backend publishes: the files of policies/agent, without their tests.
func packed(t *testing.T, more map[string]string) ([]byte, string) {
	t.Helper()
	var out bytes.Buffer
	zipped := gzip.NewWriter(&out)
	archive := tar.NewWriter(zipped)
	add := func(name string, body []byte) {
		if err := archive.WriteHeader(&tar.Header{Name: name, Mode: 0o644, Size: int64(len(body))}); err != nil {
			t.Fatal(err)
		}
		if _, err := archive.Write(body); err != nil {
			t.Fatal(err)
		}
	}
	files, err := filepath.Glob("../../../policies/agent/*.rego")
	if err != nil || len(files) < 5 {
		t.Fatalf("the rules were not found: %v %v", files, err)
	}
	for _, file := range files {
		if strings.HasSuffix(file, "_test.rego") {
			continue
		}
		body, err := os.ReadFile(file)
		if err != nil {
			t.Fatal(err)
		}
		add(filepath.Base(file), body)
	}
	for name, body := range more {
		add(name, []byte(body))
	}
	_, _ = archive.Close(), zipped.Close()
	sum := sha256.Sum256(out.Bytes())
	return out.Bytes(), "sha256:" + hex.EncodeToString(sum[:])
}

func TestTheAgentAsksTheRulesItHolds(t *testing.T) {
	body, digest := packed(t, nil)
	held := session.Credentials{PolicyBundle: body, PolicyBundleDigest: digest}
	reads := 0
	rules := &heldRules{evaluator: policy.NewEvaluator(), load: func(context.Context) (session.Credentials, error) {
		reads++
		return held, nil
	}}
	ask := func(input map[string]any, named string) (string, error) {
		said, err := rules.Evaluate(context.Background(), input, named)
		verdict, _ := said["result"].(string)
		return verdict, err
	}
	apply := map[string]any{"operation": "iac.apply", "now_rfc3339": "2026-12-23T10:00:00Z", "change_items": []any{}}
	for range 2 {
		// Nobody told the agent which environment it is, so the rules want somebody to look. The server knows that somebody did.
		if verdict, err := ask(apply, digest); err != nil || verdict != "require_approval" {
			t.Fatalf("%q %v", verdict, err)
		}
	}
	if reads != 1 || rules.BundleDigest() != digest {
		t.Fatalf("read %d times, holds %s", reads, rules.BundleDigest())
	}
	if verdict, err := ask(map[string]any{"now_rfc3339": "2026-12-23T10:00:00Z"}, digest); err != nil || verdict != "deny" {
		t.Fatalf("a command without a name: %q %v", verdict, err)
	}

	// The backend publishes other rules, and the agent adopts them when it connects.
	newer, newDigest := packed(t, map[string]string{"extra.rego": "package forgeops.extra\n"})
	if _, err := ask(apply, newDigest); err == nil || !strings.Contains(err.Error(), "this agent holds "+digest) {
		t.Fatalf("rules it does not hold: %v", err)
	}
	held = session.Credentials{PolicyBundle: newer, PolicyBundleDigest: newDigest}
	if verdict, err := ask(apply, newDigest); err != nil || verdict != "require_approval" {
		t.Fatalf("%q %v", verdict, err)
	}

	held = session.Credentials{}
	if _, err := ask(apply, "sha256:other"); err == nil || !strings.Contains(err.Error(), "holds no rules") {
		t.Fatalf("%v", err)
	}
}
