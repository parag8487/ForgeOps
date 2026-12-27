// SPDX-License-Identifier: Apache-2.0

package executor

import (
	"context"
	"crypto/rand"
	"encoding/base64"
	"encoding/json"
	"errors"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"
)

// pagesAPI is as much of Cloudflare's API as a delivery asks for besides wrangler: the websites of an account, each with
// the project of ForgeOps that made it, or nothing for one of the user's own.
type pagesAPI struct {
	mu     sync.Mutex
	calls  []string
	sites  map[string]string
	refuse bool
}

func (p *pagesAPI) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	p.mu.Lock()
	defer p.mu.Unlock()
	if r.Method != http.MethodGet {
		p.calls = append(p.calls, r.Method+" "+r.URL.Path)
	}
	answer := func(status int, body string) {
		w.WriteHeader(status)
		_, _ = w.Write([]byte(body))
	}
	name := filepath.Base(r.URL.Path)
	maker, there := p.sites[name]
	switch {
	case p.refuse || r.Header.Get("Authorization") != "Bearer"+" secret-token":
		answer(403, `{"success":false,"errors":[{"message":"Authentication error"}]}`)
	case !there:
		answer(404, `{"success":false,"errors":[{"message":"Project not found"}]}`)
	default:
		if r.Method == http.MethodDelete {
			delete(p.sites, name)
		}
		answer(200, `{"success":true,"result":{"name":"`+name+`","deployment_configs":{"production":{"env_vars":{"FORGEOPS_PROJECT":{"type":"plain_text","value":"`+maker+`"}}}}}}`)
	}
}

const thisProject = "1234abcd-0000-4000-8000-000000000000"

func deliverToPages(t *testing.T, api *pagesAPI, root string, spec deliverySpec, login *cloudflareLogin) (Result, DeploymentReport, []string) {
	t.Helper()
	server := httptest.NewServer(api)
	t.Cleanup(server.Close)
	if login != nil {
		login.API = server.URL
	}
	var told []string
	spec.Kind = "cloudflare"
	args := deploymentArgs{ProjectID: thisProject, DeploymentID: "d1", Manifests: []string{"."}, Delivery: &spec, Cloudflare: login}
	x := newDelivery(&dispatcher{root: root, secrets: newSecretEnvironment()}, args, spec, SinkFunc(func(_ int, _ string, line string) { told = append(told, line) }))
	result, err := x.cloudflare(t.Context())
	if err != nil {
		t.Fatal(err)
	}
	var report DeploymentReport
	if err := json.Unmarshal([]byte(result.Output), &report); err != nil {
		t.Fatal(err)
	}
	return result, report, told
}

func TestCloudflare_WithoutAnAccountSaysWhereToConnectOne(t *testing.T) {
	result, report, _ := deliverToPages(t, &pagesAPI{}, t.TempDir(), deliverySpec{Site: "shop", Sites: []siteUpload{{}}}, nil)
	if result.Status != "failed" || report.Phase != "account" || !strings.Contains(report.Error, "under Integrations") {
		t.Errorf("%s: %+v", result.Status, report)
	}
}

func TestCloudflare_TakingItDownRemovesTheWebsiteAndNothingElse(t *testing.T) {
	api := &pagesAPI{sites: map[string]string{"shop": thisProject, "blog": ""}}
	login := &cloudflareLogin{Token: "secret-token", AccountID: "acc"}
	result, report, _ := deliverToPages(t, api, t.TempDir(), deliverySpec{Site: "shop", Destroy: true}, login)
	if result.Status != "applied" || !report.Destroys || !report.Healthy {
		t.Errorf("%s: %+v", result.Status, report)
	}
	// Once more, when it is gone already.
	if result, _, _ = deliverToPages(t, api, t.TempDir(), deliverySpec{Site: "shop", Destroy: true}, login); result.Status != "applied" {
		t.Errorf("what is gone is gone: %s", result.Status)
	}
	if len(api.calls) != 1 || api.calls[0] != "DELETE /accounts/acc/pages/projects/shop" {
		t.Errorf("asked for %v", api.calls)
	}
	api.refuse = true
	result, report, told := deliverToPages(t, api, t.TempDir(), deliverySpec{Site: "shop", Destroy: true}, login)
	if result.Status != "failed" || !strings.Contains(report.Error, "Authentication error") {
		t.Errorf("a refusal is no removal: %s %+v", result.Status, report)
	}
	if strings.Contains(result.Output+strings.Join(told, ""), "secret-token") {
		t.Error("the token was told")
	}
}

func TestCloudflare_AWebsiteOfTheUserWithTheSameNameIsNeverTouched(t *testing.T) {
	for _, maker := range []string{"", "another-project"} {
		api := &pagesAPI{sites: map[string]string{"shop": maker}}
		login := &cloudflareLogin{Token: "secret-token", AccountID: "acc"}
		if result, _, _ := deliverToPages(t, api, t.TempDir(), deliverySpec{Site: "shop", Destroy: true}, login); result.Status != "applied" {
			t.Errorf("nothing of this project is there: %s", result.Status)
		}
		if _, there := api.sites["shop"]; !there || len(api.calls) != 0 {
			t.Fatalf("the user's website was touched: %v", api.calls)
		}
		name, made, err := login.website(t.Context(), "shop", thisProject)
		if err != nil || made != nil || name != "shop-1234abcd" {
			t.Errorf("another name is taken instead: %q %s %v", name, made, err)
		}
		// Under that other name it is found again, for the next deployment and for the removal.
		api.sites["shop-1234abcd"] = thisProject
		if name, made, _ = login.website(t.Context(), "shop", thisProject); made == nil || name != "shop-1234abcd" {
			t.Errorf("found %q", name)
		}
		if deliverToPages(t, api, t.TempDir(), deliverySpec{Site: "shop", Destroy: true}, login); len(api.sites) != 1 {
			t.Errorf("only the project's own goes: %v", api.sites)
		}
	}
}

// The whole way against Cloudflare itself: opt-in, because it needs an account. It makes a website of a name nobody has,
// opens it, publishes it a second time, and takes it down. FORGEOPS_REAL_CLOUDFLARE names a file with the token.
func TestCloudflare_ForReal(t *testing.T) {
	file, account := os.Getenv("FORGEOPS_REAL_CLOUDFLARE"), os.Getenv("FORGEOPS_REAL_CLOUDFLARE_ACCOUNT")
	if file == "" || account == "" {
		t.Skip("needs a Cloudflare account: set FORGEOPS_REAL_CLOUDFLARE and FORGEOPS_REAL_CLOUDFLARE_ACCOUNT")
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

// Against a real Docker, opt-in through FORGEOPS_REAL_DOCKER like the others. Cloudflare itself is played.
func TestCloudflare_AFolderWithoutAPageIsNotPublished(t *testing.T) {
	if os.Getenv("FORGEOPS_REAL_DOCKER") == "" {
		t.Skip("needs a Docker daemon: set FORGEOPS_REAL_DOCKER=1")
	}
	root, api := t.TempDir(), &pagesAPI{}
	dockerfile := "FROM busybox:1.37\nRUN mkdir -p /out/build && echo hello > /out/build/index.html && echo x > /out/robots.txt\n"
	if err := os.WriteFile(filepath.Join(root, "Dockerfile"), []byte(dockerfile), 0o600); err != nil {
		t.Fatal(err)
	}
	login := &cloudflareLogin{Token: "secret-token", AccountID: "acc"}
	site := siteUpload{Dockerfile: "Dockerfile", Context: ".", Path: "/out"}
	result, report, _ := deliverToPages(t, api, root, deliverySpec{Site: "shop", Sites: []siteUpload{site}}, login)
	if result.Status != "failed" || !strings.Contains(report.Error, "no index.html at the top") || !strings.Contains(report.Output, "build/") {
		t.Errorf("%s: %+v", result.Status, report)
	}
	if len(api.calls) != 0 {
		t.Errorf("nothing should be made at Cloudflare for it: %v", api.calls)
	}
}

// The real wrangler in a real container sends a real folder; only Cloudflare's end of the line is played. What it asks for
// was learned from wrangler itself, so a new version of it that works differently fails here and not at a user's.
func TestCloudflare_WranglerSendsTheFiles(t *testing.T) {
	if os.Getenv("FORGEOPS_REAL_DOCKER") == "" {
		t.Skip("needs a Docker daemon and the npm registry: set FORGEOPS_REAL_DOCKER=1")
	}
	var mu sync.Mutex
	var asked []string
	uploaded, manifest := 0, ""
	mux := http.NewServeMux()
	ok := func(result string) http.HandlerFunc {
		return func(w http.ResponseWriter, r *http.Request) {
			mu.Lock()
			defer mu.Unlock()
			asked = append(asked, r.Method+" "+r.URL.Path)
			w.Header().Set("Content-Type", "application/json")
			_, _ = w.Write([]byte(`{"success":true,"errors":[],"messages":[],"result":` + result + `}`))
		}
	}
	project := "/accounts/acc/pages/projects/shop"
	// A pass for the upload that is good until 2100, without a signature that means anything.
	part := func(text string) string { return base64.RawURLEncoding.EncodeToString([]byte(text)) }
	upload := part(`{"alg":"none"}`) + "." + part(`{"exp":4102444800}`) + ".x"
	mux.HandleFunc("GET "+project, ok(`{"name":"shop","subdomain":"shop.pages.dev","production_branch":"main","deployment_configs":{"production":{},"preview":{}}}`))
	mux.HandleFunc("GET "+project+"/upload-token", ok(`{"jwt":"`+upload+`"}`))
	mux.HandleFunc("POST /pages/assets/check-missing", func(w http.ResponseWriter, r *http.Request) {
		var sent struct{ Hashes []string }
		_ = json.NewDecoder(r.Body).Decode(&sent)
		missing, _ := json.Marshal(sent.Hashes)
		ok(string(missing))(w, r)
	})
	mux.HandleFunc("POST /pages/assets/upload", func(w http.ResponseWriter, r *http.Request) {
		var sent []json.RawMessage
		_ = json.NewDecoder(r.Body).Decode(&sent)
		mu.Lock()
		uploaded += len(sent)
		mu.Unlock()
		ok("null")(w, r)
	})
	mux.HandleFunc("POST /pages/assets/upsert-hashes", ok("null"))
	mux.HandleFunc("POST "+project+"/deployments", func(w http.ResponseWriter, r *http.Request) {
		_ = r.ParseMultipartForm(1 << 20)
		mu.Lock()
		manifest = r.FormValue("manifest")
		mu.Unlock()
		ok(`{"id":"dep1","url":"https://dep1.shop.pages.dev","environment":"production","latest_stage":{"name":"deploy","status":"success"}}`)(w, r)
	})
	mux.HandleFunc("GET "+project+"/deployments/dep1", ok(`{"id":"dep1","url":"https://dep1.shop.pages.dev","latest_stage":{"name":"deploy","status":"success"}}`))
	mux.HandleFunc("/", func(w http.ResponseWriter, r *http.Request) {
		mu.Lock()
		asked = append(asked, "NOT KNOWN "+r.Method+" "+r.URL.Path)
		mu.Unlock()
		w.WriteHeader(404)
		_, _ = w.Write([]byte(`{"success":false,"errors":[{"code":1,"message":"not played"}],"result":null}`))
	})
	listener, err := net.Listen("tcp", "0.0.0.0:0")
	if err != nil {
		t.Fatal(err)
	}
	server := &httptest.Server{Listener: listener, Config: &http.Server{Handler: mux}}
	server.Start()
	defer server.Close()

	site := t.TempDir()
	for name, body := range map[string]string{"index.html": "<h1>shop</h1>", "app.js": "console.log(1)"} {
		if err := os.WriteFile(filepath.Join(site, name), []byte(body), 0o644); err != nil { //nolint:gosec // read by a container
			t.Fatal(err)
		}
	}
	_, port, _ := net.SplitHostPort(listener.Addr().String())
	login := cloudflareLogin{Token: "secret-token", AccountID: "acc", API: "http://host.docker.internal:" + port}
	var told []string
	x := newDelivery(&dispatcher{root: site, secrets: newSecretEnvironment()}, deploymentArgs{}, deliverySpec{Site: "shop"}, SinkFunc(func(_ int, _ string, line string) { told = append(told, line) }))
	outcome, err := x.wrangler(t.Context(), login, site, "shop")
	if err != nil || !outcome.Passed {
		t.Fatalf("wrangler did not send it: %v\n%s\nasked for: %v", err, outcome.Output, asked)
	}
	if uploaded != 2 || !strings.Contains(manifest, "/index.html") {
		t.Errorf("%d files arrived, manifest %s, asked for %v", uploaded, manifest, asked)
	}
	if strings.Contains(strings.Join(outcome.Command, " "), "secret-token") {
		t.Error("the token stood on a command line, where every user of the computer can read it")
	}
}
