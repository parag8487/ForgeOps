// SPDX-License-Identifier: Apache-2.0

package executor

import (
	"context"
	"path/filepath"
	"slices"
	"strings"
	"testing"
)

func TestRealDocker_AnEarlierVersionRunsAgainAndIsTakenDown(t *testing.T) {
	requireRealDocker(t)
	root := filepath.Join(t.TempDir(), "forgeops-back-one")
	image := strings.Replace(okServer, "USER nobody", "RUN mkdir /kept && chown nobody /kept\nUSER nobody", 1)
	version := func(text string) {
		writeFiles(t, root, map[string]string{"api.image": image, "app.py": strings.Replace(app, "VERSION", text, 1)})
	}
	version("one")
	spec := deliverySpec{Kind: "docker", ContainerPort: 8000, HostPort: 18481, Volumes: []string{"/kept"}}
	cleanup := testDelivery(t, root, spec, "api.image")
	name := cleanup.containerName("api.image")
	t.Cleanup(func() {
		cleanup.remove(context.Background(), name)
		_, _ = cleanup.runner.Run(context.Background(), "sh", "-c", "docker image ls -q forgeops/"+name+" | xargs -r docker image rm -f")
		_, _ = cleanup.runner.Run(context.Background(), "docker", "volume", "rm", name+"-kept")
	})
	_, first := deliverForReal(t, root, spec, "api.image")
	version("two")
	if _, second := deliverForReal(t, root, spec, "api.image"); fetch(t, second.Address) != "two" {
		t.Fatalf("%+v", second)
	}
	// The code on this computer is still the second version, and nothing of it may run.
	back := spec
	back.Versions = first.Images
	result, third := deliverForReal(t, root, back, "api.image")
	if result.Status != "applied" || fetch(t, third.Address) != "one" || third.Images["image"] == "" {
		t.Fatalf("%s: %+v", result.Status, third)
	}
	gone := spec
	gone.Versions = map[string]string{"image": "forgeops/" + name + ":never-was"}
	if result, report := deliverForReal(t, root, gone, "api.image"); result.Status != "failed" || report.Phase != "image" || fetch(t, third.Address) != "one" {
		t.Fatalf("a version that is not there must change nothing: %s %+v", result.Status, report)
	}

	down := spec
	down.Destroy = true
	if result, report := deliverForReal(t, root, down, "api.image"); result.Status != "destroyed" || !report.Destroys {
		t.Fatalf("%s: %+v", result.Status, report)
	}
	if left, err := cleanup.runner.Run(context.Background(), "docker", "container", "inspect", name); err == nil && left.Passed {
		t.Fatal("the container is still there")
	}
	if volume, err := cleanup.runner.Run(context.Background(), "docker", "volume", "inspect", name+"-kept"); err != nil || !volume.Passed {
		t.Fatal("what the application had stored was deleted with it")
	}
}

func TestRealDocker_AnEarlierVersionOfAStackRunsAgainAndIsTakenDown(t *testing.T) {
	requireRealDocker(t)
	root := filepath.Join(t.TempDir(), "forgeops-back-stack")
	stack := "services:\n  web:\n    build: {context: ., dockerfile: api.image}\n    ports: [\"18482:8000\"]\n    volumes: [kept:/kept]\nvolumes:\n  kept: {}\n"
	version := func(text string) {
		writeFiles(t, root, map[string]string{"stack.yaml": stack, "api.image": okServer, "app.py": strings.Replace(app, "VERSION", text, 1)})
	}
	version("one")
	spec := deliverySpec{Kind: "compose"}
	cleanup := testDelivery(t, root, spec, "stack.yaml")
	project := cleanup.workspaceName()
	t.Cleanup(func() {
		_, _ = cleanup.runner.Run(context.Background(), "docker", "compose", "-p", project, "down", "-v", "--rmi", "local", "--remove-orphans")
		_, _ = cleanup.runner.Run(context.Background(), "sh", "-c", "docker image ls -q forgeops/kept-"+project+"-web | xargs -r docker image rm -f")
	})
	_, first := deliverForReal(t, root, spec, "stack.yaml")
	if first.Images["web"] == "" {
		t.Fatalf("nobody could go back to this: %+v", first)
	}
	version("two")
	if _, second := deliverForReal(t, root, spec, "stack.yaml"); fetch(t, second.Address) != "two" {
		t.Fatalf("%+v", second)
	}
	back := spec
	back.Versions = first.Images
	if result, third := deliverForReal(t, root, back, "stack.yaml"); result.Status != "applied" || fetch(t, third.Address) != "one" {
		t.Fatalf("%s: %+v", result.Status, third)
	}
	down := spec
	down.Destroy = true
	if result, report := deliverForReal(t, root, down, "stack.yaml"); result.Status != "destroyed" {
		t.Fatalf("%s: %+v", result.Status, report)
	}
	if volume, err := cleanup.runner.Run(context.Background(), "docker", "volume", "inspect", project+"_kept"); err != nil || !volume.Passed {
		t.Fatal("what the stack had stored was deleted with it")
	}
}

func TestAnImageThatKeptItsNameStillReachesTheCluster(t *testing.T) {
	fakeProgram(t, "kubectl", "fakekubectl")
	restarts := func(images string, rebuilt ...string) bool {
		home := fakeProgram(t, "kubectl", "fakekubectl")
		writeFiles(t, home, map[string]string{"images": images})
		x := testDelivery(t, t.TempDir(), deliverySpec{Kind: "kubernetes"})
		x.report.Applied = []string{"deployment.apps/web unchanged", "service/web unchanged"}
		x.rebuilt = map[string]bool{}
		for _, image := range rebuilt {
			x.rebuilt[image] = true
		}
		x.restartWhatRunsOld(context.Background(), false)
		if len(rebuilt) == 0 {
			return false
		}
		return slices.ContainsFunc(callsOf(t, home), func(call toolCall) bool {
			return strings.Contains(strings.Join(call.Args, " "), "rollout restart deployment/web")
		})
	}
	if !restarts("shop:1.0.0 sidecar:3", "shop:1.0.0") {
		t.Error("the cluster runs the old version, and it was reported as deployed")
	}
	if restarts("other:1.0.0", "shop:1.0.0") {
		t.Error("a workload that has nothing to do with it was restarted")
	}
}

func TestTakingDownAClustersStepKeepsWhatItHasStored(t *testing.T) {
	home := fakeProgram(t, "kubectl", "fakekubectl")
	writeFiles(t, home, map[string]string{"objects": `{"kind":"List","items":[{"kind":"Namespace","metadata":{"name":"shop"}},
	 {"kind":"PersistentVolumeClaim","metadata":{"name":"orders","namespace":"shop"}},{"kind":"Deployment","metadata":{"name":"web","namespace":"shop"}}]}`})
	x := testDelivery(t, t.TempDir(), deliverySpec{Kind: "kubernetes", Destroy: true})
	result, err := x.takeDownManifests(context.Background(), []manifestTarget{{"-f", "web.yaml"}})
	if err != nil || result.Status != "destroyed" {
		t.Fatalf("%+v %v", result, err)
	}
	var deleted []string
	for _, call := range callsOf(t, home) {
		if call.Args[0] == "delete" {
			deleted = append(deleted, strings.Join(call.Args[1:], " "))
		}
	}
	if len(deleted) != 1 || deleted[0] != "deployment/web --ignore-not-found --namespace shop" {
		t.Fatalf("deleted %v, and a namespace takes everything in it along, the data first of all", deleted)
	}
}
