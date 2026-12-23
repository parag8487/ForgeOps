// SPDX-License-Identifier: Apache-2.0

package executor

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"
)

func TestAnEnvFileMeansWhatTheApplicationReadsInIt(t *testing.T) {
	got := parseEnvFile(strings.Join([]string{
		"# a comment",
		"PLAIN=value",
		"export EXPORTED=yes",
		`QUOTED="postgres://u@db/shop"`,
		`SINGLE='keeps ${PLAIN} and # as they are'`,
		"COMMENTED=value # why it is so",
		"HASH=abc#def",
		`ESCAPED="line one\nline two"`,
		"EMPTY=",
		"SPACED = around ",
		"JOINED=${PLAIN}/path",
		"DOLLAR=pa$$word$X",
		"UNKNOWN=${NOT_DEFINED_HERE}",
		`KEY="-----FIRST-----`,
		"abc=def",
		`-----LAST-----"`,
		"AFTER=still read",
		"not a variable",
	}, "\r\n"))
	want := map[string]string{
		"PLAIN": "value", "EXPORTED": "yes", "QUOTED": "postgres://u@db/shop", "SINGLE": "keeps ${PLAIN} and # as they are",
		"COMMENTED": "value", "HASH": "abc#def", "ESCAPED": "line one\nline two", "EMPTY": "", "SPACED": "around",
		"JOINED": "value/path", "DOLLAR": "pa$$word$X", "UNKNOWN": "${NOT_DEFINED_HERE}",
		"KEY": "-----FIRST-----\nabc=def\n-----LAST-----", "AFTER": "still read",
	}
	for name, value := range want {
		if got[name] != value {
			t.Errorf("%s is %q, want %q", name, got[name], value)
		}
	}
	if len(got) != len(want) {
		t.Errorf("%d variables were read, want %d: %v", len(got), len(want), got)
	}
}

func TestDockerIsGivenValuesByNameAndForgeOpsHasTheLastWord(t *testing.T) {
	root := t.TempDir()
	writeFiles(t, root, map[string]string{".env": "DATABASE_URL=\"postgres://local\"\nDOCKER_HOST=tcp://elsewhere:2375\nMODE=dev\n"})
	x := testDelivery(t, root, deliverySpec{Environment: []string{"DATABASE_URL", "SMTP_PASSWORD"}})
	x.args.Variables = map[string]string{"DATABASE_URL": "postgres://production-secret"}

	if _, missing := x.environment(); !slices.Equal(missing, []string{"SMTP_PASSWORD"}) {
		t.Fatalf("missing is %v", missing)
	}
	flags, env := x.dockerVariables()
	said := strings.Join(flags, " ")
	if strings.Contains(said, "production-secret") || !strings.Contains(said, "-e DATABASE_URL") {
		t.Fatalf("a value is on the command line, or its name is not: %s", said)
	}
	if !slices.Contains(env, "DATABASE_URL=postgres://production-secret") || !slices.Contains(env, "MODE=dev") {
		t.Fatalf("docker is given %v", env)
	}
	if slices.ContainsFunc(env, func(pair string) bool { return strings.HasPrefix(pair, "DOCKER_HOST=") }) {
		t.Fatal("the application's DOCKER_HOST would send docker itself to another computer")
	}
	if !strings.Contains(said, "-e DOCKER_HOST=tcp://elsewhere:2375") {
		t.Fatalf("the container does not get its DOCKER_HOST: %s", said)
	}
	if x.masked("postgres://production-secret") != "***" {
		t.Fatal("a value from ForgeOps can appear in a report")
	}
}

// onACluster delivers one manifest with the stand-in kubectl, and returns its calls.
func onACluster(t *testing.T, answers map[string]string, spec deliverySpec, variables map[string]string) (Result, DeploymentReport, []toolCall) {
	t.Helper()
	home, root := fakeProgram(t, "kubectl", "fakekubectl"), t.TempDir()
	for file, body := range answers {
		if err := os.WriteFile(filepath.Join(home, file), []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	writeFiles(t, root, map[string]string{"deploy/web.yaml": "kind: Deployment\n", ".env": "UNRELATED=stays-at-home\n"})
	x := testDelivery(t, root, spec, "deploy/web.yaml")
	x.args.Namespace, x.args.Variables, x.wait = "shop", variables, time.Second
	result, err := x.kubernetes(context.Background(), []string{filepath.Join(root, "deploy", "web.yaml")})
	if err != nil {
		t.Fatal(err)
	}
	var report DeploymentReport
	if err := json.Unmarshal([]byte(result.Output), &report); err != nil {
		t.Fatal(err)
	}
	return result, report, callsOf(t, home)
}

func TestAClusterStepGetsItsValuesAsOneSecretBeforeAnythingElse(t *testing.T) {
	spec := deliverySpec{Kind: "kubernetes", Environment: []string{"DATABASE_URL"}, Secret: "shop-values"}
	result, report, calls := onACluster(t, nil, spec, map[string]string{"DATABASE_URL": "postgres://production-secret", "OTHER": "not asked for"})
	if result.Status != "succeeded" && result.Status != "applied" {
		t.Fatalf("reported %s: %+v", result.Status, report)
	}
	var written []string
	secretAt, manifestAt := -1, -1
	for index, call := range calls {
		said := strings.Join(call.Args, " ")
		if strings.Contains(said, "production-secret") || strings.Contains(strings.Join(call.Env, "\n"), "production-secret") {
			t.Fatalf("the value is visible outside kubectl's input: %s", said)
		}
		if call.Stdin != "" {
			written = append(written, call.Stdin)
			if strings.Contains(call.Stdin, `"Secret"`) {
				secretAt = index
			}
		}
		if strings.Contains(said, "web.yaml") {
			manifestAt = index
		}
	}
	if secretAt < 0 || manifestAt < secretAt {
		t.Fatalf("the Secret was written at %d and the manifest applied at %d", secretAt, manifestAt)
	}
	var secret struct {
		Metadata   struct{ Name, Namespace string }
		StringData map[string]string
	}
	if err := json.Unmarshal([]byte(written[len(written)-1]), &secret); err != nil {
		t.Fatal(err)
	}
	if secret.Metadata.Name != "shop-values" || secret.Metadata.Namespace != "shop" || len(secret.StringData) != 1 || secret.StringData["DATABASE_URL"] != "postgres://production-secret" {
		t.Fatalf("the Secret is %+v", secret)
	}
	if !strings.Contains(written[0], `"Namespace"`) {
		t.Fatalf("a Secret needs its namespace to exist first: %s", written[0])
	}
}

func TestASecretThatForgeOpsDidNotMakeIsLeftAlone(t *testing.T) {
	spec := deliverySpec{Kind: "kubernetes", Environment: []string{"DATABASE_URL"}, Secret: "shop-values"}
	result, report, calls := onACluster(t, map[string]string{"secret": "argocd||DATABASE_URL ", "namespace": "yes"}, spec, map[string]string{"DATABASE_URL": "a-value-from-development"})
	if result.Status == "failed" {
		t.Fatalf("reported %+v", report)
	}
	for _, call := range calls {
		if call.Stdin != "" {
			t.Fatalf("somebody else's Secret was overwritten: %v", call.Args)
		}
	}
}

func TestAValueThatIsNowhereStopsTheStepAndOneInTheClusterDoesNot(t *testing.T) {
	spec := deliverySpec{Kind: "kubernetes", Environment: []string{"DATABASE_URL"}, Secret: "shop-values"}
	result, report, calls := onACluster(t, nil, spec, nil)
	if result.Status != "failed" || report.Phase != "configuration" || !strings.Contains(report.Error, "DATABASE_URL") {
		t.Fatalf("reported %s: %+v", result.Status, report)
	}
	for _, call := range calls {
		if slices.Contains(call.Args, "apply") {
			t.Fatal("something was applied although a value is missing")
		}
	}
	// The same step from a computer without the value: the cluster has had it since the last time.
	if result, report, _ = onACluster(t, map[string]string{"secret": "forgeops|x|DATABASE_URL ", "namespace": "yes"}, spec, nil); result.Status == "failed" {
		t.Fatalf("reported %+v", report)
	}
}

func TestARunningWorkloadReadsAChangedValue(t *testing.T) {
	spec := deliverySpec{Kind: "kubernetes", Environment: []string{"DATABASE_URL"}, Secret: "shop-values"}
	variables := map[string]string{"DATABASE_URL": "the-new-password"}
	restarted := func(answers map[string]string) bool {
		_, _, calls := onACluster(t, answers, spec, variables)
		return slices.ContainsFunc(calls, func(call toolCall) bool {
			return strings.Contains(strings.Join(call.Args, " "), "rollout restart deployment/web")
		})
	}
	if !restarted(map[string]string{"namespace": "yes", "secret": "forgeops|the old digest|DATABASE_URL ", "applied": "deployment.apps/web unchanged"}) {
		t.Error("the value changed and the workload did not, so it still runs with the old one")
	}
	if restarted(map[string]string{"namespace": "yes", "secret": "forgeops|" + valuesDigest(variables) + "|DATABASE_URL ", "applied": "deployment.apps/web unchanged"}) {
		t.Error("nothing changed, and a healthy workload was restarted")
	}
}
