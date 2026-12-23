// SPDX-License-Identifier: Apache-2.0
package scanner

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/parag8487/ForgeOps/agent/internal/secretscan"
)

// A file the walk leaves out is NAMED. A 4 GB model beside a small service decides how that service is deployed,
// and a report that silently omits it describes a different project.
func TestBuildReport_NamesWhatItDidNotRead(t *testing.T) {
	root := t.TempDir()
	write := func(name string, body []byte) {
		t.Helper()
		full := filepath.Join(root, filepath.FromSlash(name))
		if err := os.MkdirAll(filepath.Dir(full), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(full, body, 0o600); err != nil {
			t.Fatal(err)
		}
	}
	write("serve.py", []byte("print('hi')\n"))
	write("weights/model.onnx", []byte(strings.Repeat("a", 5000)))
	write("logo.png", []byte{0x89, 'P', 'N', 'G', 0, 0})
	write(".env", []byte("TOKEN=live-value\n"))
	write("node_modules/x/big.js", []byte(strings.Repeat("a", 5000)))

	redactor, err := secretscan.NewScanner()
	if err != nil {
		t.Fatal(err)
	}
	rs, err := NewReportScanner(1000, "", redactor)
	if err != nil {
		t.Fatal(err)
	}
	report, err := rs.BuildReport(context.Background(), root)
	if err != nil {
		t.Fatal(err)
	}

	got := map[string]SkippedFile{}
	for _, s := range report.Inventory.Skipped {
		got[s.Path] = s
	}
	if s := got["weights/model.onnx"]; s.SizeBytes != 5000 || !strings.Contains(s.Reason, "larger than") {
		t.Errorf("the oversized file was not reported: %+v", got)
	}
	if got["logo.png"].Reason != "binary" {
		t.Errorf("the binary file was not reported: %+v", got)
	}
	if !strings.Contains(got[".env"].Reason, "never read") {
		t.Errorf("the secret file was not reported: %+v", got)
	}
	if _, listed := got["node_modules/x/big.js"]; listed {
		t.Error("a dependency directory was walked")
	}

	encoded, err := json.Marshal(report)
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(string(encoded), "live-value") {
		t.Error("the content of a secret file reached the report")
	}
}

// The backend refuses `null` for a list, and refuses the whole report with it.
func TestBuildReport_NoSkippedFilesIsAnEmptyList(t *testing.T) {
	root := t.TempDir()
	if err := os.WriteFile(filepath.Join(root, "main.py"), []byte("x = 1\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	redactor, err := secretscan.NewScanner()
	if err != nil {
		t.Fatal(err)
	}
	rs, _ := NewReportScanner(DefaultMaxFileSize, "", redactor)
	report, err := rs.BuildReport(context.Background(), root)
	if err != nil {
		t.Fatal(err)
	}
	encoded, _ := json.Marshal(report)
	if !strings.Contains(string(encoded), `"skipped":[]`) {
		t.Errorf("skipped is not an empty list in %s", encoded)
	}
}
