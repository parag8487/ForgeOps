// SPDX-License-Identifier: Apache-2.0

package executor

// The delivery against a REAL Docker daemon, opt-in through FORGEOPS_REAL_DOCKER like the other suites that need one.

import (
	"context"
	"encoding/json"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"testing"
	"time"
)

const okServer = `FROM python:3.13-slim
WORKDIR /srv
COPY app.py ./
USER nobody
EXPOSE 8000
CMD ["python", "app.py"]
`

const app = `import http.server, os, sys
print("starting", flush=True)
if os.path.exists("/srv/broken"): sys.exit("ConfigError: the database url is not set")
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b"VERSION")
    def log_message(self, *a): pass
http.server.HTTPServer(("0.0.0.0", 8000), H).serve_forever()
`

func deliverForReal(t *testing.T, root string, spec deliverySpec, manifests ...string) (Result, DeploymentReport) {
	t.Helper()
	d := &dispatcher{root: root, secrets: newSecretEnvironment()}
	args := deploymentArgs{ProjectID: "p", DeploymentID: time.Now().Format("150405.000000"), Manifests: manifests, HealthTimeoutSeconds: 60, Delivery: &spec}
	x := newDelivery(d, args, spec, SinkFunc(func(int, string, string) {}))
	resolved := []string{}
	for _, m := range manifests {
		resolved = append(resolved, filepath.Join(root, filepath.FromSlash(m)))
	}
	x.recordFiles(resolved)
	ctx, cancel := context.WithTimeout(context.Background(), 4*time.Minute)
	defer cancel()
	var result Result
	var err error
	if spec.Kind == "compose" {
		result, err = x.compose(ctx, resolved)
	} else {
		result, err = x.docker(ctx, resolved[0])
	}
	if err != nil {
		t.Fatal(err)
	}
	var report DeploymentReport
	if err := json.Unmarshal([]byte(result.Output), &report); err != nil {
		t.Fatal(err)
	}
	return result, report
}

func snapshotTree(t *testing.T, root string) string {
	t.Helper()
	var entries []string
	_ = filepath.Walk(root, func(path string, info os.FileInfo, err error) error {
		if err == nil && !info.IsDir() {
			body, _ := os.ReadFile(path)
			entries = append(entries, path+"\x00"+string(body))
		}
		return nil
	})
	sort.Strings(entries)
	return strings.Join(entries, "\x01")
}

func fetch(t *testing.T, address string) string {
	t.Helper()
	response, err := http.Get(address) //nolint:gosec // a container this test started
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = response.Body.Close() }()
	body, _ := io.ReadAll(response.Body)
	return string(body)
}

func TestRealDocker_AnImageRunsReplacesTheOldOneAndIsPutBackWhenItFails(t *testing.T) {
	requireRealDocker(t)
	root := filepath.Join(t.TempDir(), "forgeops-deliver-one")
	// What a volume starts with is what the image has there, and that includes who may write to it.
	image := strings.Replace(okServer, "USER nobody", "RUN mkdir /kept && chown nobody /kept\nUSER nobody", 1)
	writeFiles(t, root, map[string]string{"ops/api.image": image, "app.py": strings.Replace(app, "VERSION", "one", 1)})
	name := testDelivery(t, root, deliverySpec{}, "ops/api.image").containerName("ops/api.image")
	cleanup := testDelivery(t, root, deliverySpec{}, "ops/api.image")
	t.Cleanup(func() {
		cleanup.remove(context.Background(), name)
		cleanup.remove(context.Background(), name+"-previous")
		_, _ = cleanup.runner.Run(context.Background(), "sh", "-c", "docker image ls -q forgeops/"+name+" | xargs -r docker image rm -f")
		_, _ = cleanup.runner.Run(context.Background(), "docker", "volume", "rm", name+"-kept")
	})
	spec := deliverySpec{Kind: "docker", ContainerPort: 8000, HostPort: 18471, Volumes: []string{"/kept"}}

	before := snapshotTree(t, root)
	result, report := deliverForReal(t, root, spec, "ops/api.image")
	if result.Status != "applied" || !report.Healthy {
		t.Fatalf("%s: %+v", result.Status, report)
	}
	if got := fetch(t, report.Address); got != "one" {
		t.Fatalf("%s answered %q", report.Address, got)
	}
	if snapshotTree(t, root) != before {
		t.Fatal("the delivery changed the workspace; it has to use the approved files as they are")
	}
	if len(report.FileDigests["ops/api.image"]) != 64 {
		t.Errorf("no digest of what was built: %+v", report.FileDigests)
	}

	inside := func(command string) string {
		outcome, err := cleanup.runner.Run(context.Background(), "docker", "exec", name, "sh", "-c", command)
		if err != nil || !outcome.Passed {
			t.Fatalf("%s: %v %s", command, err, outcome.Output)
		}
		return strings.TrimSpace(outcome.Output)
	}
	inside("echo first > /kept/note && echo first > /tmp/note")
	writeFiles(t, root, map[string]string{"app.py": strings.Replace(app, "VERSION", "two", 1)})
	if _, report = deliverForReal(t, root, spec, "ops/api.image"); fetch(t, report.Address) != "two" {
		t.Fatalf("the new version is not the one running: %+v", report)
	}
	if got := inside("cat /kept/note; ls /tmp"); got != "first" {
		t.Fatalf("the new container has %q; it should have what was kept and nothing else", got)
	}

	writeFiles(t, root, map[string]string{"broken": "", "ops/api.image": strings.Replace(image, "COPY app.py ./", "COPY app.py broken ./", 1)})
	result, report = deliverForReal(t, root, spec, "ops/api.image")
	if result.Status != "degraded" || report.Healthy {
		t.Fatalf("a version that crashes was accepted: %+v", report)
	}
	if !strings.Contains(report.Logs[name], "ConfigError: the database url is not set") {
		t.Errorf("the crash's own words are missing: %+v", report.Logs)
	}
	if !strings.Contains(report.Error, "previous one is running again") || fetch(t, "http://localhost:18471") != "two" {
		t.Errorf("the previous version is not running again: %s", report.Error)
	}
}

func TestRealDocker_ABuildThatFailsReportsWhy(t *testing.T) {
	requireRealDocker(t)
	root := filepath.Join(t.TempDir(), "forgeops-deliver-build")
	writeFiles(t, root, map[string]string{"Dockerfile": "FROM python:3.13-slim\nCOPY missing.txt ./\nRUN true\n"})
	result, report := deliverForReal(t, root, deliverySpec{Kind: "docker"}, "Dockerfile")
	if result.Status != "failed" || report.Phase != "image build" || !strings.Contains(report.Output, "missing.txt") {
		t.Fatalf("%s: %+v", result.Status, report)
	}
	if !strings.HasPrefix(report.Command, "docker build") {
		t.Errorf("the command is missing: %q", report.Command)
	}
}

const stack = `services:
  prepare:
    build: {context: .., dockerfile: ops/image}
    command: ["python", "-c", "print('prepared')"]
  web:
    build: {context: .., dockerfile: ops/image}
    environment: {GREETING: "${GREETING}"}
    ports: ["18472:8000"]
    depends_on:
      prepare: {condition: service_completed_successfully}
`

func TestRealDocker_AStackWithAOneOffJobRunsAndATakenPortIsNamed(t *testing.T) {
	requireRealDocker(t)
	root := filepath.Join(t.TempDir(), "forgeops-deliver-stack")
	writeFiles(t, root, map[string]string{"ops/image": okServer, "app.py": strings.Replace(app, "VERSION", "stack", 1), "ops/stack.yaml": stack, ".env": "GREETING=hello-there\n"})
	spec := deliverySpec{Kind: "compose", Environment: []string{"GREETING"}}
	cleanup := testDelivery(t, root, spec, "ops/stack.yaml")
	t.Cleanup(func() {
		_, _ = cleanup.runner.Run(context.Background(), "docker", "compose", "-p", cleanup.workspaceName(), "-f", filepath.Join(root, "ops", "stack.yaml"), "down", "--rmi", "local")
	})
	before := snapshotTree(t, root)
	result, report := deliverForReal(t, root, spec, "ops/stack.yaml")
	if result.Status != "applied" || len(report.Workloads) != 2 {
		t.Fatalf("%s: %+v", result.Status, report)
	}
	if got := fetch(t, "http://localhost:18472"); got != "stack" {
		t.Fatalf("answered %q", got)
	}
	if snapshotTree(t, root) != before {
		t.Fatal("the delivery changed the workspace")
	}

	other := filepath.Join(t.TempDir(), "forgeops-deliver-other")
	writeFiles(t, other, map[string]string{"ops/image": okServer, "app.py": app, "ops/stack.yaml": stack})
	result, report = deliverForReal(t, other, deliverySpec{Kind: "compose"}, "ops/stack.yaml")
	if result.Status != "failed" || report.Phase != "ports" || !strings.Contains(report.Error, "18472") || !strings.Contains(report.Error, "forgeops-deliver-stack") || !strings.Contains(report.Error, "port 18473 is free") {
		t.Fatalf("a taken port was not explained: %+v", report)
	}
}

// What Compose prints when a job of the stack fails is that a condition was not met. The reason is in the job's own log.
func TestRealDocker_AJobThatFailsIsNamedAndItsLastWordsAreKept(t *testing.T) {
	requireRealDocker(t)
	root := filepath.Join(t.TempDir(), "forgeops-deliver-job")
	failing := strings.Replace(stack, `"print('prepared')"`, `"import sys; print('no such table: users'); sys.exit(3)"`, 1)
	failing = strings.Replace(failing, "18472", "18473", 1)
	writeFiles(t, root, map[string]string{"ops/image": okServer, "app.py": app, "ops/stack.yaml": failing, ".env": "GREETING=hello-there\n"})
	cleanup := testDelivery(t, root, deliverySpec{Kind: "compose"}, "ops/stack.yaml")
	t.Cleanup(func() {
		_, _ = cleanup.runner.Run(context.Background(), "docker", "compose", "-p", cleanup.workspaceName(), "-f", filepath.Join(root, "ops", "stack.yaml"), "down", "--rmi", "local")
	})
	result, report := deliverForReal(t, root, deliverySpec{Kind: "compose"}, "ops/stack.yaml")
	if result.Status != "failed" || !strings.Contains(report.Error, "prepare stopped with exit code 3") {
		t.Fatalf("%s: %q", result.Status, report.Error)
	}
	if len(report.Logs) != 1 || !strings.Contains(report.Logs["prepare"], "no such table: users") {
		t.Fatalf("the logs are %v", report.Logs)
	}
}

func TestRealDocker_AMissingVariableIsSaidBeforeAnythingIsBuilt(t *testing.T) {
	requireRealDocker(t)
	root := filepath.Join(t.TempDir(), "forgeops-deliver-env")
	writeFiles(t, root, map[string]string{"Dockerfile": okServer, "app.py": app})
	result, report := deliverForReal(t, root, deliverySpec{Kind: "docker", Environment: []string{"DATABASE_URL"}}, "Dockerfile")
	if result.Status != "failed" || report.Phase != "configuration" || !strings.Contains(report.Error, "DATABASE_URL") {
		t.Fatalf("%+v", report)
	}
}
