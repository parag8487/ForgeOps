// SPDX-License-Identifier: Apache-2.0

package executor

// The decisions of a delivery that need no daemon: what a file is, what a container's state means, whether a port is
// really answering, and that a report carries everything except a secret. `deliver_docker_test.go` runs the real thing.

import (
	"context"
	"encoding/json"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/parag8487/ForgeOps/agent/internal/validator"
)

func writeFiles(t *testing.T, root string, files map[string]string) {
	t.Helper()
	for name, body := range files {
		full := filepath.Join(root, filepath.FromSlash(name))
		if err := os.MkdirAll(filepath.Dir(full), 0o755); err != nil {
			t.Fatal(err)
		}
		// Readable for everybody, as the agent writes its files: a container that is not root has to read its copy.
		if err := os.WriteFile(full, []byte(body), 0o644); err != nil {
			t.Fatal(err)
		}
	}
}

func testDelivery(t *testing.T, root string, spec deliverySpec, manifests ...string) *delivery {
	t.Helper()
	d := &dispatcher{root: root, secrets: newSecretEnvironment()}
	return newDelivery(d, deploymentArgs{ProjectID: "p", DeploymentID: "11111111-2222", Manifests: manifests}, spec, SinkFunc(func(int, string, string) {}))
}

func TestHowAFileIsDeliveredFollowsFromWhatIsInIt(t *testing.T) {
	root := t.TempDir()
	cases := map[string]struct{ body, want string }{
		"ops/api.image":       {"# api\nARG V=1\nFROM node:22\n", "docker"},
		"web.Dockerfile":      {"FROM x\n", "docker"},
		"ops/stack.yaml":      {"services:\n  web:\n    image: x\n", "compose"},
		"deploy/web.yaml":     {"apiVersion: v1\nkind: Service\n", "kubernetes"},
		"chart/Chart.yaml":    {"apiVersion: v2\nname: x\n", "helm"},
		"docker-compose.yaml": {"services: {web: {image: x}}\n", "compose"},
	}
	for name, tc := range cases {
		writeFiles(t, root, map[string]string{name: tc.body})
		if got := inferKind(filepath.Join(root, filepath.FromSlash(name))); got != tc.want {
			t.Errorf("%s is delivered as %s, want %s", name, got, tc.want)
		}
	}
}

func inspected(t *testing.T, document string) inspectedContainer {
	t.Helper()
	var seen inspectedContainer
	if err := json.Unmarshal([]byte(document), &seen); err != nil {
		t.Fatal(err)
	}
	return seen
}

func TestWhatAContainersStateMeans(t *testing.T) {
	cases := []struct {
		name, state string
		age         time.Duration
		ready, over bool
		says        string
	}{
		{"crashed", `{"State":{"Status":"exited","ExitCode":1}}`, time.Second, false, true, "exit code 1"},
		{"crash loop", `{"State":{"Status":"restarting","ExitCode":137},"RestartCount":3}`, time.Second, false, true, "keeps crashing"},
		{"health check fails", `{"State":{"Status":"running","Health":{"Status":"unhealthy","Log":[{"ExitCode":1,"Output":"wget: not found"}]}}}`, time.Minute, false, true, "wget: not found"},
		{"still starting", `{"State":{"Status":"running","Health":{"Status":"starting"}}}`, time.Minute, false, false, "not passed yet"},
		{"a worker is watched first", `{"State":{"Status":"running"}}`, 3 * time.Second, false, false, "watching"},
		{"a worker that stays up", `{"State":{"Status":"running"}}`, 11 * time.Second, true, false, "running"},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			ready, over, detail := judgeContainer(inspected(t, tc.state), tc.age, 0, "")
			if ready != tc.ready || over != tc.over || !strings.Contains(detail, tc.says) {
				t.Fatalf("got ready=%v over=%v %q", ready, over, detail)
			}
		})
	}
}

func portOf(t *testing.T, address string) int {
	t.Helper()
	_, text, err := net.SplitHostPort(address)
	if err != nil {
		t.Fatal(err)
	}
	port, _ := strconv.Atoi(text)
	return port
}

func TestAPortCountsOnlyWhenSomethingBehindItAnswers(t *testing.T) {
	status := http.StatusOK
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/healthz" {
			w.WriteHeader(http.StatusInternalServerError)
			return
		}
		w.WriteHeader(status)
	}))
	defer server.Close()
	port := portOf(t, server.Listener.Addr().String())
	for code, want := range map[int]bool{200: true, 404: true, 302: true, 502: false} {
		status = code
		if ok, detail := answers(port, ""); ok != want {
			t.Errorf("a root that answers %d counted as %v (%s)", code, ok, detail)
		}
	}
	if ok, detail := answers(port, "/healthz"); ok || !strings.Contains(detail, "500") {
		t.Errorf("a failing health route passed: %s", detail)
	}

	// An application may answer only under the names it knows, and a browser on this computer calls it localhost.
	strict := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch {
		case !strings.HasPrefix(r.Host, "localhost:"):
			w.WriteHeader(http.StatusBadRequest)
		case r.URL.Path == "/":
			_, _ = w.Write([]byte(`<html><link rel="stylesheet" href="/static/gone.css"></html>`))
		default:
			w.WriteHeader(http.StatusNotFound)
		}
	}))
	defer strict.Close()
	port = portOf(t, strict.Listener.Addr().String())
	if ok, detail := answers(port, ""); !ok || !strings.Contains(detail, "HTTP 200") {
		t.Errorf("it was called by a name it does not know: %s", detail)
	}
	if said := missingFromPage(port, true); !strings.Contains(said, "/static/gone.css") {
		t.Errorf("its page was not looked at: %q", said)
	}

	listen := func(handle func(net.Conn)) int {
		listener, err := net.Listen("tcp", "127.0.0.1:0")
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { _ = listener.Close() })
		go func() {
			for {
				connection, acceptErr := listener.Accept()
				if acceptErr != nil {
					return
				}
				go handle(connection)
			}
		}()
		return portOf(t, listener.Addr().String())
	}
	// Docker's proxy in front of a container that listens on another port.
	if ok, _ := answers(listen(func(c net.Conn) { _ = c.Close() }), ""); ok {
		t.Error("a port that closes every connection counted as answering")
	}
	// A database: it accepts the connection and waits for a protocol this is not speaking.
	if ok, detail := answers(listen(func(c net.Conn) {
		buffer := make([]byte, 64)
		if n, _ := c.Read(buffer); n > 0 {
			_ = c.Close()
			return
		}
	}), ""); !ok {
		t.Errorf("a database's port did not count: %s", detail)
	}
	if ok, detail := answers(1, ""); ok || !strings.Contains(detail, "nothing answers") {
		t.Errorf("a closed port: %v %s", ok, detail)
	}
}

func TestAStackIsJudgedByWhatEachServiceIsFor(t *testing.T) {
	x := testDelivery(t, t.TempDir(), deliverySpec{Kind: "compose"}, "stack.yaml")
	rows := composeRows(`{"Name":"s-migrate-1","Service":"migrate","State":"exited","ExitCode":0}
{"Name":"s-worker-1","Service":"worker","State":"running"}`)
	workloads, over := x.judgeStack(rows, 12*time.Second)
	if over || len(unready(workloads)) > 0 {
		t.Fatalf("a finished job and a steady worker were not accepted: %+v", workloads)
	}
	workloads, over = x.judgeStack(composeRows(`[{"Name":"s-api-1","Service":"api","State":"exited","ExitCode":1}]`), time.Second)
	if !over || len(unready(workloads)) == 0 || !strings.Contains(workloads[0].Detail, "exit code 1") {
		t.Fatalf("a crashed service: %+v over=%v", workloads, over)
	}
}

func TestNothingRunningIsNotASuccess(t *testing.T) {
	x := testDelivery(t, t.TempDir(), deliverySpec{Kind: "compose"}, "stack.yaml")
	result, err := x.finished()
	if err != nil || result.Status != "degraded" || !strings.Contains(result.Output, "nothing is running") {
		t.Fatalf("%+v %v", result, err)
	}
}

func TestAFailureCarriesItsOutputAndNoSecret(t *testing.T) {
	root := t.TempDir()
	// Put together here, so that no line of this repository looks like a credential to a scanner.
	hidden := strings.Join([]string{"made", "up", "for", "this", "test"}, "-")
	writeFiles(t, root, map[string]string{".env": "# local\nexport API_TOKEN=\"" + hidden + "\"\nPORT=80\nEMPTY=\n"})
	x := testDelivery(t, root, deliverySpec{Kind: "docker", Environment: []string{"API_TOKEN", "EMPTY", "DATABASE_URL"}}, "Dockerfile")
	x.d.secrets.put("p", map[string]string{"INJECTED": "another-secret-1"})
	envFile, missing := x.environment()
	if envFile == "" || strings.Join(missing, ",") != "DATABASE_URL,EMPTY" {
		t.Fatalf("env file %q, missing %v", envFile, missing)
	}
	result, _ := x.failed("image build", "it failed", validator.Outcome{
		Command: []string{"docker", "build", "."},
		Output:  strings.Repeat("noise\n", 9000) + "token " + hidden + " and another-secret-1\nthe reason on port 80",
	})
	var report DeploymentReport
	if err := json.Unmarshal([]byte(result.Output), &report); err != nil {
		t.Fatal(err)
	}
	if result.Status != "failed" || report.Phase != "image build" || report.Command != "docker build ." {
		t.Fatalf("%+v", report)
	}
	if !strings.Contains(report.Output, "the reason on port 80") {
		t.Error("the end of the output, where the reason is, was lost")
	}
	if strings.Contains(result.Output, hidden) || strings.Contains(result.Output, "another-secret") {
		t.Error("a secret left the machine")
	}
	if len(result.Output) > 40*1024 {
		t.Errorf("the report is %d bytes", len(result.Output))
	}
}

func TestAContainersNameIsStableAndItsOwn(t *testing.T) {
	root := filepath.Join(t.TempDir(), "My Shop")
	if err := os.Mkdir(root, 0o755); err != nil {
		t.Fatal(err)
	}
	name := func(file string) string { return testDelivery(t, root, deliverySpec{}).containerName(file) }
	if name("Dockerfile") != "my-shop" || name("services/api/Dockerfile") != "my-shop-services-api" || name("worker.Dockerfile") != "my-shop-worker" {
		t.Fatalf("%s, %s, %s", name("Dockerfile"), name("services/api/Dockerfile"), name("worker.Dockerfile"))
	}
}

func TestWhatHasToSurviveIsKeptInAVolumeOfItsOwn(t *testing.T) {
	x := testDelivery(t, t.TempDir(), deliverySpec{Volumes: []string{"/var/lib/links/", "/data"}})
	flags, err := x.volumes("links")
	if err != nil || strings.Join(flags, " ") != "-v links-var-lib-links:/var/lib/links -v links-data:/data" {
		t.Fatalf("%v, %v", flags, err)
	}
	for _, wrong := range []string{"data", "/", "", "/a:/etc", "/../etc,readonly"} {
		x.spec.Volumes = []string{wrong}
		if _, err := x.volumes("links"); err == nil {
			t.Errorf("%q was accepted as a directory to keep", wrong)
		}
	}
}

func TestPublishedPortsAreReadFromEveryForm(t *testing.T) {
	got := publishedPorts("0.0.0.0:3000->3000/tcp, [::]:3000->3000/tcp, 127.0.0.1:5433->5432/tcp, 9000/tcp")
	if len(got) != 2 || !got[3000] || !got[5433] {
		t.Fatalf("%v", got)
	}
}

func TestBaseImagesLeaveOutStages(t *testing.T) {
	root := t.TempDir()
	writeFiles(t, root, map[string]string{"Dockerfile": "FROM --platform=linux/amd64 node:22 AS build\nFROM build AS test\nFROM scratch\nfrom nginx:1.27 as run\n"})
	if got := strings.Join(parseDockerfileImages(filepath.Join(root, "Dockerfile")), ","); got != "node:22,nginx:1.27" {
		t.Fatal(got)
	}
}

func TestASelectorIsReadFromKubectlsJSON(t *testing.T) {
	if got := labelSelector(`{"app":"shop","tier":"web"}`); got != "app=shop,tier=web" {
		t.Fatal(got)
	}
}

func TestATakenPortIsLeftForTheNextFreeOne(t *testing.T) {
	listener, err := net.Listen("tcp", ":0")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = listener.Close() }()
	taken := portOf(t, listener.Addr().String())
	if got := freePort(taken); got == taken || got > taken+200 {
		t.Fatalf("port %d is taken and %d was chosen", taken, got)
	}
}

func TestAnImageGoesOnlyToARegistryItsNameSpellsOut(t *testing.T) {
	// Docker sends a name without a host to Docker Hub. Nobody asked for that.
	for image, spelled := range map[string]bool{
		"registry.example.com/team/web:1.0": true,
		"ghcr.io/me/web:1.0":                true,
		"docker.io/me/web:1.0":              true,
		"localhost:5000/web:1.0":            true,
		"localhost/web:1.0":                 true,
		"web:1.0":                           false,
		"me/web:1.0":                        false,
	} {
		if got := namesRegistry(image); got != spelled {
			t.Errorf("namesRegistry(%q) = %v", image, got)
		}
	}
	x := newDelivery(&dispatcher{root: t.TempDir()}, deploymentArgs{}, deliverySpec{}, SinkFunc(func(int, string, string) {}))
	x.report.ClusterContext = "my-company"
	outcome, err := x.offerImage(context.Background(), "web:1.0")
	if err != nil || outcome.Passed || len(outcome.Command) != 0 || !strings.Contains(outcome.Output, "docker.io/you/web:1.0") {
		t.Fatalf("it has to say how to name it, and run nothing: %+v %v", outcome, err)
	}
}
