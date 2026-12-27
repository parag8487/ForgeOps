// SPDX-License-Identifier: Apache-2.0

//go:build realcloudflare

package executor

import (
	"context"
	"crypto/rand"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// The whole way against Cloudflare itself. It makes a website of a name nobody has, opens it, publishes it a second time, and
// takes it down. It needs an account, so it is only built when somebody asks for it, and then it does not skip:
//
//	FORGEOPS_REAL_CLOUDFLARE=<file with the token> FORGEOPS_REAL_CLOUDFLARE_ACCOUNT=<id> \
//	  go test -tags realcloudflare ./internal/executor -run Cloudflare_ForReal -v
func TestCloudflare_ForReal(t *testing.T) {
	file, account := os.Getenv("FORGEOPS_REAL_CLOUDFLARE"), os.Getenv("FORGEOPS_REAL_CLOUDFLARE_ACCOUNT")
	if file == "" || account == "" {
		t.Fatal("needs a Cloudflare account: set FORGEOPS_REAL_CLOUDFLARE and FORGEOPS_REAL_CLOUDFLARE_ACCOUNT")
	}
	token, err := os.ReadFile(file) //nolint:gosec // named by whoever runs the test
	if err != nil {
		t.Fatal(err)
	}
	login := &cloudflareLogin{Token: strings.TrimSpace(string(token)), AccountID: account}
	project := strings.ToLower(rand.Text())
	root, name := t.TempDir(), "forgeops-test-"+project[:8]
	deliver := func(spec deliverySpec) (Result, DeploymentReport) {
		spec.Kind, spec.Site = "cloudflare", name
		var told []string
		args := deploymentArgs{ProjectID: project, DeploymentID: "d1", Manifests: []string{"."}, Delivery: &spec, Cloudflare: login}
		x := newDelivery(&dispatcher{root: root, secrets: newSecretEnvironment()}, args, spec, SinkFunc(func(_ int, _ string, line string) { told = append(told, line) }))
		result, err := x.cloudflare(context.WithoutCancel(t.Context()))
		if err != nil {
			t.Fatal(err)
		}
		var report DeploymentReport
		_ = json.Unmarshal([]byte(result.Output), &report)
		if strings.Contains(result.Output+strings.Join(told, ""), login.Token) {
			t.Error("the token was told")
		}
		t.Logf("%s %s %s\n%s", result.Status, report.Address, report.Error, strings.Join(told, "\n"))
		return result, report
	}
	t.Cleanup(func() { deliver(deliverySpec{Destroy: true}) })
	for _, words := range []string{"the first version", "the second version"} {
		dockerfile := "FROM busybox:1.37\nRUN mkdir -p /out && echo '<h1>" + words + "</h1>' > /out/index.html\n"
		if err := os.WriteFile(filepath.Join(root, "Dockerfile"), []byte(dockerfile), 0o600); err != nil {
			t.Fatal(err)
		}
		result, report := deliver(deliverySpec{Sites: []siteUpload{{Dockerfile: "Dockerfile", Context: ".", Path: "/out"}}})
		if result.Status != "applied" || !report.Healthy {
			t.Fatalf("%s: %+v", result.Status, report)
		}
		shown := ""
		for range 20 {
			if answer, err := http.Get(report.Address + "/?" + rand.Text()); err == nil { //nolint:noctx // a test
				body, _ := io.ReadAll(answer.Body)
				_ = answer.Body.Close()
				if shown = string(body); strings.Contains(shown, words) {
					break
				}
			}
			time.Sleep(3 * time.Second)
		}
		if !strings.Contains(shown, words) {
			t.Fatalf("visitors see %q instead of %q", shown, words)
		}
	}
	if result, _ := deliver(deliverySpec{Destroy: true}); result.Status != "applied" {
		t.Errorf("taking it down: %s", result.Status)
	}
	if _, err := login.ask(t.Context(), http.MethodGet, "/accounts/"+account+"/pages/projects/"+name, nil); !errors.Is(err, errNothingThere) {
		t.Errorf("it is still at Cloudflare: %v", err)
	}
}
