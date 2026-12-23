// SPDX-License-Identifier: Apache-2.0

package executor

import (
	"context"
	"path/filepath"
	"slices"
	"testing"
	"time"
)

// The first live run failed here: the plan named the Dockerfile and the .dockerignore beside the Compose file, which is
// what a person should see before they confirm it, and all three were handed to Compose.
func TestAToolIsGivenOnlyTheFilesItReads(t *testing.T) {
	root := t.TempDir()
	writeFiles(t, root, map[string]string{
		"docker-compose.yml":       "services:\n  web:\n    build: .\n    ports: !override [\"80:80\"]\n",
		"compose.override.yml":     "x-shared: {a: 1}\nnetworks:\n  default: {}\n",
		"broken-compose.yml":       "services:\n  web: [\n",
		"Dockerfile":               "FROM node:22\n",
		".dockerignore":            "node_modules\n",
		"ops/prometheus.yml":       "scrape_configs: []\n",
		"ops/empty.yml":            "",
		"deploy/web.yaml":          "# the application\n---\napiVersion: v1\nkind: Service\n---\napiVersion: apps/v1\nkind: Deployment\n",
		"deploy/list.json":         `{"apiVersion": "v1", "kind": "List", "items": []}`,
		"db/init.sql":              "SELECT 1;\n",
		"build/api.Containerfile":  "FROM python:3.13\n",
		"build/api.containerignor": "x\n",
	})
	cases := []struct {
		kind        string
		given, want []string
	}{
		{"compose", []string{"Dockerfile", "docker-compose.yml", ".dockerignore", "ops/prometheus.yml", "compose.override.yml", "db/init.sql"}, []string{"docker-compose.yml", "compose.override.yml"}},
		{"compose", []string{"Dockerfile", "broken-compose.yml"}, []string{"broken-compose.yml"}},
		{"docker", []string{".dockerignore", "build/api.Containerfile"}, []string{"build/api.Containerfile"}},
		{"kubernetes", []string{"Dockerfile", "deploy/web.yaml", "ops/prometheus.yml", "deploy/list.json", "docker-compose.yml", "ops/empty.yml"}, []string{"deploy/web.yaml", "deploy/list.json"}},
		// Nothing fits, so the tool gets what was approved and says itself what is wrong with it.
		{"compose", []string{"ops/prometheus.yml"}, []string{"ops/prometheus.yml"}},
		{"helm", []string{"chart/Chart.yaml", "values-prod.yaml"}, []string{"chart/Chart.yaml", "values-prod.yaml"}},
	}
	for _, tc := range cases {
		x := testDelivery(t, root, deliverySpec{Kind: tc.kind}, tc.given...)
		var full []string
		for _, name := range tc.given {
			full = append(full, filepath.Join(root, filepath.FromSlash(name)))
		}
		var got []string
		for _, file := range x.forTool(full) {
			got = append(got, x.shown(file))
		}
		if !slices.Equal(got, tc.want) {
			t.Errorf("%s was given %v out of %v, want %v", tc.kind, got, tc.given, tc.want)
		}
	}
}

func TestAKustomizationIsAppliedAsOneAndWhatItCoversIsNotAppliedAgain(t *testing.T) {
	home, root := fakeProgram(t, "kubectl", "fakekubectl"), t.TempDir()
	writeFiles(t, root, map[string]string{
		"k8s/namespace.yaml":              "apiVersion: v1\nkind: Namespace\n",
		"k8s/base/web.yaml":               "apiVersion: apps/v1\nkind: Deployment\n",
		"k8s/base/kustomization.yaml":     "resources: [web.yaml]\n",
		"k8s/prod/replicas.yaml":          "apiVersion: apps/v1\nkind: Deployment\n",
		"k8s/prod/kustomization.yml":      "resources:\n  - ../base\npatches:\n  - path: replicas.yaml\n",
		"k8s/monitoring/Kustomization":    "components: [../base]\n",
		"k8s/unrelated/alone.yaml":        "apiVersion: v1\nkind: ConfigMap\n",
		"k8s/base-but-not-base/other.yml": "apiVersion: v1\nkind: ConfigMap\n",
	})
	names := []string{"k8s/namespace.yaml", "k8s/base/web.yaml", "k8s/base/kustomization.yaml", "k8s/prod/replicas.yaml", "k8s/prod/kustomization.yml", "k8s/monitoring/Kustomization", "k8s/unrelated/alone.yaml", "k8s/base-but-not-base/other.yml"}
	x := testDelivery(t, root, deliverySpec{Kind: "kubernetes"}, names...)
	x.wait = time.Second
	var full []string
	for _, name := range names {
		full = append(full, filepath.Join(root, filepath.FromSlash(name)))
	}
	if _, err := x.kubernetes(context.Background(), x.forTool(full)); err != nil {
		t.Fatal(err)
	}
	var applied []string
	for _, call := range callsOf(t, home) {
		if at := slices.Index(call.Args, "apply"); at >= 0 && at+2 < len(call.Args) {
			relative, _ := filepath.Rel(root, call.Args[at+2])
			applied = append(applied, call.Args[at+1]+" "+filepath.ToSlash(relative))
		}
	}
	want := []string{"-f k8s/namespace.yaml", "-k k8s/prod", "-k k8s/monitoring", "-f k8s/unrelated/alone.yaml", "-f k8s/base-but-not-base/other.yml"}
	if !slices.Equal(applied, want) {
		t.Fatalf("applied %v, want %v", applied, want)
	}
}
