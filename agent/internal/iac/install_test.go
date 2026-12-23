// SPDX-License-Identifier: Apache-2.0

package iac

import (
	"archive/zip"
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"go.uber.org/zap"

	"github.com/parag8487/ForgeOps/agent/internal/telemetry"
)

func TestOnlyTheReleaseItKnowsIsInstalled(t *testing.T) {
	var archive bytes.Buffer
	writer := zip.NewWriter(&archive)
	for _, name := range []string{"LICENSE", filepath.Base(OwnBinary(""))} {
		file, _ := writer.Create(name)
		_, _ = file.Write([]byte("the content of " + name))
	}
	_ = writer.Close()
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) { _, _ = w.Write(archive.Bytes()) }))
	defer server.Close()
	sum := sha256.Sum256(archive.Bytes())

	other := t.TempDir()
	if _, err := install(context.Background(), other, server.URL, "0000", func(string) {}); err == nil {
		t.Fatal("something else was installed")
	}
	if entries, _ := os.ReadDir(other); len(entries) != 0 {
		t.Fatalf("it left something behind: %v", entries)
	}
	state := t.TempDir()
	path, err := install(context.Background(), state, server.URL, hex.EncodeToString(sum[:]), func(string) {})
	if err != nil || path != OwnBinary(state) {
		t.Fatalf("%s %v", path, err)
	}
	if body, _ := os.ReadFile(path); string(body) != "the content of "+filepath.Base(path) {
		t.Fatalf("%s", body)
	}
	server.Close()
	if again, err := install(context.Background(), state, server.URL, "", func(string) {}); err != nil || again != path {
		t.Fatalf("what is there is not fetched again: %v", err)
	}
}

func TestAPlanIsReadWholeAndAStateIsShownToNobody(t *testing.T) {
	shown := 0
	runner := NewTofuRunner(DefaultTofuConfig(), zap.NewNop(), telemetry.NoopTracer{})
	runner.SetSink(func(string, string) { shown++ })
	document := `{"password":"` + strings.Repeat("x", 300_000) + `"}`
	lines := runner.forReading().scanPipe(strings.NewReader(document), "stdout")
	if len(lines) != 1 || lines[0] != document || shown != 0 {
		t.Fatalf("%d line(s), the first of %d bytes, %d shown", len(lines), len(lines[0]), shown)
	}
	if runner.scanPipe(strings.NewReader("Creating...\n"), "stdout"); shown != 1 {
		t.Fatal("what the tool says while it works is still shown")
	}
}
