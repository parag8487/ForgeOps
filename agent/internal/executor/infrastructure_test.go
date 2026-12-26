// SPDX-License-Identifier: Apache-2.0

package executor

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/parag8487/ForgeOps/agent/internal/cloud"
	"github.com/parag8487/ForgeOps/agent/internal/iac"
)

// fakeTool puts a stand-in for the infrastructure tool, under `name`, on an otherwise empty PATH.
func fakeTool(t *testing.T, name string) string {
	t.Helper()
	if name == "" {
		home := t.TempDir()
		t.Setenv("PATH", home)
		return home
	}
	return fakeProgram(t, name, "faketofu")
}

// builtPrograms keeps each stand-in after its first build.
var builtPrograms sync.Map

// fakeProgram puts a program from testdata, under the name of the one it stands in for, on an otherwise empty PATH.
func fakeProgram(t *testing.T, name, source string) string {
	t.Helper()
	home := t.TempDir()
	binary := filepath.Join(home, name)
	if runtime.GOOS == "windows" {
		binary += ".exe"
	}
	if built, ok := builtPrograms.Load(source); ok {
		if err := os.WriteFile(binary, built.([]byte), 0o755); err != nil {
			t.Fatal(err)
		}
	} else {
		if output, err := exec.Command("go", "build", "-o", binary, "./testdata/"+source).CombinedOutput(); err != nil {
			t.Fatalf("building the stand-in: %v\n%s", err, output)
		}
		body, err := os.ReadFile(binary)
		if err != nil {
			t.Fatal(err)
		}
		builtPrograms.Store(source, body)
	}
	t.Setenv("PATH", home)
	return home
}

type toolCall struct {
	Args  []string `json:"args"`
	Env   []string `json:"env"`
	Stdin string   `json:"stdin"`
}

func callsOf(t *testing.T, home string) []toolCall {
	t.Helper()
	file, err := os.Open(filepath.Join(home, "calls.log"))
	if err != nil {
		t.Fatalf("the tool was never called: %v", err)
	}
	defer func() { _ = file.Close() }()
	var calls []toolCall
	scanner := bufio.NewScanner(file)
	scanner.Buffer(nil, 1<<20)
	for scanner.Scan() {
		var call toolCall
		if err := json.Unmarshal(scanner.Bytes(), &call); err != nil {
			t.Fatal(err)
		}
		calls = append(calls, call)
	}
	return calls
}

// collectedProgress keeps what the user was shown.
type collectedProgress struct {
	mu    sync.Mutex
	lines []string
}

func (c *collectedProgress) Progress(_ int, _, message string) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.lines = append(c.lines, message)
}

func (c *collectedProgress) contains(text string) bool {
	c.mu.Lock()
	defer c.mu.Unlock()
	return strings.Contains(strings.Join(c.lines, "\n"), text)
}

// module is one infrastructure module of a project, worked on by one agent.
type module struct {
	t    *testing.T
	home string
	root string
	d    *dispatcher
	args infrastructureArgs
	said *collectedProgress
}

func moduleFor(t *testing.T, tool string) *module {
	t.Helper()
	m := &module{t: t, home: fakeTool(t, tool), root: t.TempDir(), said: &collectedProgress{}}
	m.d = &dispatcher{root: m.root, stateDir: t.TempDir(), secrets: newSecretEnvironment(), now: time.Now}
	m.args = infrastructureArgs{Directory: "infra", ProjectID: "p-1", ProjectName: "Corner Shop", EnvironmentName: "production"}
	if err := os.MkdirAll(filepath.Join(m.root, "infra"), 0o755); err != nil {
		t.Fatal(err)
	}
	return m
}

func (m *module) tell(name, content string) {
	m.t.Helper()
	if err := os.WriteFile(filepath.Join(m.home, name), []byte(content), 0o600); err != nil {
		m.t.Fatal(err)
	}
}

func (m *module) run(what func(context.Context, *dispatcher, infrastructureArgs, ProgressSink) (Result, error)) (string, InfrastructureReport) {
	m.t.Helper()
	result, err := what(context.Background(), m.d, m.args, m.said)
	if err != nil {
		m.t.Fatalf("a failure is a result, and this was an error: %v", err)
	}
	var report InfrastructureReport
	if err := json.Unmarshal([]byte(result.Output), &report); err != nil {
		m.t.Fatal(err)
	}
	return result.Status, report
}

// agreed plans the module, and takes the plan for agreed to.
func (m *module) agreed() InfrastructureReport {
	m.t.Helper()
	status, plan := m.run(planInfrastructure)
	if status != "planned" || plan.PlanDigest == "" {
		m.t.Fatalf("reported %s %+v", status, plan)
	}
	m.args.PlanDigest = plan.PlanDigest
	return plan
}

func (m *module) verbs() string {
	m.t.Helper()
	if _, err := os.Stat(filepath.Join(m.home, "calls.log")); err != nil {
		return ""
	}
	var verbs []string
	for _, call := range callsOf(m.t, m.home) {
		verbs = append(verbs, call.Args[0])
	}
	return strings.Join(verbs, " ")
}

const shownPlan = `{"resource_changes": [
 {"address": "aws_instance.app", "mode": "managed", "type": "aws_instance", "change": {"actions": ["create"], "after": {"user_data": "DB_PASS=correct-horse"}}},
 {"address": "aws_db_instance.main", "mode": "managed", "type": "aws_db_instance", "change": {"actions": ["update"], "before": {"password": "old-secret", "name": "shop", "id": "x"},
  "after": {"password": "new-secret", "name": "shop"}, "after_unknown": {"id": true}}},
 {"address": "aws_eip.old", "mode": "managed", "type": "aws_eip", "change": {"actions": ["delete", "create"]}},
 {"address": "aws_s3_bucket.kept", "mode": "managed", "type": "aws_s3_bucket", "change": {"actions": ["no-op"]}},
 {"address": "data.aws_region.now", "mode": "data", "type": "aws_region", "change": {"actions": ["read"]}}]}`

func TestAPlanSaysWhatWouldHappenAndChangesNothing(t *testing.T) {
	m := moduleFor(t, "tofu")
	m.tell("show.json", shownPlan)
	m.args.VarFiles = []string{"prod.tfvars"}
	plan := m.agreed()
	if verbs := m.verbs(); verbs != "init validate plan show" {
		t.Fatalf("the tool was called as %q", verbs)
	}
	var told []string
	for _, one := range plan.Actions {
		told = append(told, one.Action+" "+one.Address+" "+strings.Join(one.Changes, ","))
	}
	if all := strings.Join(told, "; "); all != "create aws_instance.app ; update aws_db_instance.main id,password; replace aws_eip.old " {
		t.Fatalf("the user would read: %s", all)
	}
	if encoded, _ := json.Marshal(plan); strings.Contains(string(encoded), "secret") || strings.Contains(string(encoded), "correct-horse") {
		t.Fatalf("a value left the computer: %s", encoded)
	}
	if !m.said.contains("1 to create, 1 to change, 1 to replace") {
		t.Fatal("nothing was said about the result")
	}
}

func TestThePlanSomebodyAgreedToIsCarriedOut(t *testing.T) {
	m := moduleFor(t, "tofu")
	m.agreed()
	status, report := m.run(applyInfrastructure)
	if status != "applied" || !report.Applied || !report.Healthy || report.StateSerial != 7 || report.ResourceCount != 2 {
		t.Fatalf("reported %s %+v", status, report)
	}
	if report.Address != "http://203.0.113.9" || report.Outputs["ports"] != "[80,443]" {
		t.Fatalf("the user is not told where it runs: %+v", report)
	}
	if _, told := report.Outputs["db_password"]; told {
		t.Fatal("a sensitive output left the computer")
	}
	if !m.said.contains("aws_instance.app: Creating...") {
		t.Fatal("nothing was said while the resources were being created")
	}
	left := 0
	for _, directory := range []string{m.root, m.d.stateDir} {
		_ = filepath.WalkDir(directory, func(path string, entry os.DirEntry, _ error) error {
			if !entry.IsDir() {
				left++
				t.Logf("left behind: %s", path)
			}
			return nil
		})
	}
	if left != 0 {
		t.Fatal("a plan holds every value, secrets included, and must not outlive its apply")
	}
	if status, _ := m.run(applyInfrastructure); status != "failed" || strings.Count(m.verbs(), "apply") != 1 {
		t.Fatal("one yes is good for one apply")
	}
}

func TestNothingIsAppliedThatNobodyAgreedTo(t *testing.T) {
	planFile := func(m *module) string {
		return filepath.Join(m.d.stateDir, "iac", "p-1", "production", "infra", "plan")
	}
	for name, change := range map[string]func(m *module){
		"no yes at all":            func(m *module) { m.args.PlanDigest = "" },
		"a yes to another plan":    func(m *module) { m.args.PlanDigest = strings.Repeat("0", 64) },
		"a plan that was replaced": func(m *module) { _ = os.WriteFile(planFile(m), []byte("another plan"), 0o600) },
		"a plan that is gone":      func(m *module) { _ = os.Remove(planFile(m)) },
		"a plan of yesterday":      func(m *module) { m.d.now = func() time.Time { return time.Now().Add(25 * time.Hour) } },
		"another environment":      func(m *module) { m.args.EnvironmentName = "staging" },
	} {
		t.Run(name, func(t *testing.T) {
			m := moduleFor(t, "tofu")
			m.agreed()
			change(m)
			status, report := m.run(applyInfrastructure)
			if status != "failed" || report.Phase != "plan" || report.Applied || !strings.Contains(report.Error, "again") {
				t.Fatalf("reported %s %+v", status, report)
			}
			if strings.Contains(m.verbs(), "apply") {
				t.Fatal("it was applied")
			}
		})
	}
}

func TestTakingDownIsPlannedAsSuch(t *testing.T) {
	m := moduleFor(t, "tofu")
	m.args.Destroy = true
	m.args.Environment = []string{"TF_VAR_nobody_supplied"} // it is not needed for deleting something
	if plan := m.agreed(); !plan.Destroys {
		t.Fatal("the plan does not say that it deletes everything")
	}
	if arguments := strings.Join(callsOf(t, m.home)[1].Args, " "); !strings.Contains(arguments, "-destroy") {
		t.Fatalf("called with %s", arguments)
	}
	if status, report := m.run(applyInfrastructure); status != "destroyed" || !report.Applied {
		t.Fatalf("reported %s %+v", status, report)
	}
	if _, err := os.Stat(filepath.Join(m.d.stateDir, "iac", "p-1", "production", "infra")); err == nil {
		t.Fatal("hundreds of megabytes of providers were left behind for nothing")
	}
}

func TestAFailureOfTheToolIsReportedWithItsPhaseAndItsOwnWords(t *testing.T) {
	for _, phase := range []string{"init", "validate", "plan", "apply"} {
		t.Run(phase, func(t *testing.T) {
			m := moduleFor(t, "tofu")
			if phase == "apply" {
				m.agreed()
			}
			m.tell("fail", phase)
			step := planInfrastructure
			if phase == "apply" {
				step = applyInfrastructure
			}
			status, report := m.run(step)
			if status != "failed" || report.Applied || !strings.Contains(report.Phase, phase) || !strings.Contains(report.Error, ": "+phase+" did not work") {
				t.Fatalf("reported %s %+v", status, report)
			}
			if !strings.Contains(report.Output, "Error: "+phase+" did not work") || !strings.Contains(report.Output, "line 3") {
				t.Fatalf("the tool's own words are gone: %q", report.Output)
			}
		})
	}
}

// Seen live: three minutes went into an image for another processor, and then a line of the module could not be read.
func TestAMistakeInTheModuleIsFoundBeforeAnythingIsBuilt(t *testing.T) {
	for _, phase := range []string{"init", "validate"} {
		m := moduleFor(t, "tofu")
		m.args.Images = []imageBuild{{Name: "web", Dockerfile: "Dockerfile"}} // without a registry this fails as soon as it is tried
		m.tell("fail", phase)
		if status, report := m.run(planInfrastructure); status != "failed" || !strings.Contains(report.Phase, phase) {
			t.Fatalf("%s: reported %s %+v", phase, status, report)
		}
	}
}

func TestAMistakeInTheModuleIsShownWithItsLine(t *testing.T) {
	m := moduleFor(t, "tofu")
	m.tell("validate.json", `{"valid": false, "diagnostics": [
	 {"severity": "warning", "summary": "Deprecated"},
	 {"severity": "error", "summary": "Unsupported block type", "detail": "Blocks of type \"backup_policy\" are not expected here.",
	  "range": {"filename": "main.tf", "start": {"line": 81}}, "snippet": {"context": "resource \"aws_efs_file_system\" \"links\"", "code": "  backup_policy { status = \"ENABLED\" }"}}]}`)
	status, report := m.run(planInfrastructure)
	want := "Error: Unsupported block type\n  on main.tf line 81, in resource \"aws_efs_file_system\" \"links\":\n  81:   backup_policy { status = \"ENABLED\" }\n" +
		"Blocks of type \"backup_policy\" are not expected here."
	if status != "failed" || report.Output != want {
		t.Fatalf("reported %s %q", status, report.Output)
	}
}

func TestTheUsersCloudCredentialsReachTheToolAndNothingElseDoes(t *testing.T) {
	m := moduleFor(t, "tofu")
	m.tell("fail", "plan")
	t.Setenv("AWS_PROFILE", "shop")
	otherKey, variable := "LLM_API_"+"KEY", "TF_VAR_pass"+"word"
	t.Setenv(otherKey, "not-for-a-provider")
	env := variable + "=correct-horse-battery\nAPP_SECRET=only-for-the-app\nDATABASE_URL=postgres://x\n"
	if err := os.WriteFile(filepath.Join(m.root, ".env"), []byte(env), 0o600); err != nil {
		t.Fatal(err)
	}
	m.args.Environment = []string{"DATABASE_URL"}
	_, report := m.run(planInfrastructure)

	seen := strings.Join(callsOf(t, m.home)[1].Env, "\n")
	for _, wanted := range []string{"AWS_PROFILE=shop", variable + "=correct-horse-battery", "DATABASE_URL=postgres://x", "TF_VAR_name=corner-shop", "TF_VAR_environment=production"} {
		if !strings.Contains(seen, wanted) {
			t.Errorf("%s did not reach the tool", strings.SplitN(wanted, "=", 2)[0])
		}
	}
	for _, unwanted := range []string{otherKey, "APP_SECRET"} {
		if strings.Contains(seen, unwanted) {
			t.Errorf("%s was handed to the tool and its providers", unwanted)
		}
	}
	if strings.Contains(report.Output, "correct-horse") || m.said.contains("correct-horse") {
		t.Fatal("a secret is in the report")
	}
	if !strings.Contains(report.Output, `password "***"`) {
		t.Fatalf("the output is not what the tool said: %q", report.Output)
	}
}

func TestAVariableNobodySuppliedIsNamedBeforeAnythingRuns(t *testing.T) {
	m := moduleFor(t, "tofu")
	m.args.Environment = []string{"TF_VAR_domain"}
	status, report := m.run(planInfrastructure)
	if status != "failed" || report.Phase != "configuration" || !strings.Contains(report.Error, "TF_VAR_domain") {
		t.Fatalf("reported %s %+v", status, report)
	}
	if m.verbs() != "" {
		t.Fatal("the tool was called although a value is missing")
	}
}

func TestAnyOfTheProgramsServesAndTheAgentsOwnComesFirst(t *testing.T) {
	m := moduleFor(t, "terraform")
	if plan := m.agreed(); plan.Tool != "terraform" {
		t.Fatalf("reported %+v", plan)
	}
	own := iac.OwnBinary(m.d.stateDir)
	program, err := os.ReadFile(filepath.Join(m.home, filepath.Base(strings.Replace(own, "tofu", "terraform", 1))))
	if err != nil {
		if program, err = os.ReadFile(filepath.Join(m.home, "terraform"+filepath.Ext(own))); err != nil {
			t.Fatal(err)
		}
	}
	if err := errors.Join(os.MkdirAll(filepath.Dir(own), 0o755), os.WriteFile(own, program, 0o755)); err != nil {
		t.Fatal(err)
	}
	if plan := m.agreed(); plan.Tool != "tofu" {
		t.Fatalf("the one that was installed because the other was not good enough is not used: %+v", plan)
	}
	none := moduleFor(t, "")
	if status, report := none.run(planInfrastructure); status != "failed" || report.Phase != "tool" || !strings.Contains(report.Error, "ForgeOps can install it") {
		t.Fatalf("reported %s %+v", status, report)
	}
}

func TestAPasswordForTheRegistryIsGoneAfterThePush(t *testing.T) {
	usual := t.TempDir()
	t.Setenv("DOCKER_CONFIG", usual)
	if err := errors.Join(os.MkdirAll(filepath.Join(usual, "contexts", "meta", "abc"), 0o755),
		os.WriteFile(filepath.Join(usual, "contexts", "meta", "abc", "meta.json"), []byte("{}"), 0o600),
		os.WriteFile(filepath.Join(usual, "config.json"), []byte(`{"currentContext":"desktop-linux","credsStore":"desktop","auths":{"ghcr.io":{}}}`), 0o600)); err != nil {
		t.Fatal(err)
	}
	directory, forget, err := dockerSignedIn("1.dkr.ecr.eu-west-1.amazonaws.com", "AWS", "long-password")
	if err != nil {
		t.Fatal(err)
	}
	written, _ := os.ReadFile(filepath.Join(directory, "config.json"))
	if text := string(written); !strings.Contains(text, "desktop-linux") || strings.Contains(text, "credsStore") || strings.Contains(text, "ghcr.io") {
		t.Errorf("Docker has to be found as always, and nothing else is needed: %s", text)
	}
	if _, err := os.Stat(filepath.Join(directory, "contexts", "meta", "abc", "meta.json")); err != nil {
		t.Error("the context is named and not there")
	}
	if forget(); fileThere(directory) {
		t.Error("the password is still on this computer")
	}
	if kept, _ := os.ReadFile(filepath.Join(usual, "config.json")); strings.Contains(string(kept), "amazonaws") {
		t.Error("the user's own configuration was changed")
	}
}

func fileThere(path string) bool { _, err := os.Stat(path); return err == nil }

func TestTheFirstDeploymentHasNothingToCompareWith(t *testing.T) {
	document := func(values string) []byte {
		return []byte(`{"prior_state":{"values":` + values + `},"configuration":{"root_module":{}}}`)
	}
	for values, there := range map[string]bool{
		`{}`: false,
		`{"root_module":{"resources":[{"mode":"data","type":"aws_vpc"}]}}`:                           false,
		`{"root_module":{"resources":[{"mode":"data"},{"mode":"managed"}]}}`:                         true,
		`{"root_module":{"child_modules":[{"child_modules":[{"resources":[{"mode":"managed"}]}]}]}}`: true,
	} {
		if _, found := priorState(document(values)); found != there {
			t.Errorf("%s: %v", values, found)
		}
	}
	if _, found := priorState([]byte(`{"configuration":{}}`)); found {
		t.Error("there was no state at all")
	}
}

func TestWhatWasStoppedOnPurposeIsNotBroken(t *testing.T) {
	yes, no := true, false
	parts := []cloud.Part{{Name: "web", State: "paused", Healthy: &yes}, {Name: "machine", State: "stopped", Healthy: &no, Detail: "status check: stopped"},
		{Name: "balancer", State: "0 of 1 answer", Healthy: &no, Evidence: "502"}, {Name: "site", State: "Deployed", Healthy: &yes}}
	if !atRest(parts) || parts[1].State != "paused" || parts[1].Healthy != nil || parts[2].Healthy != nil || parts[2].Evidence != "" || !*parts[3].Healthy {
		t.Fatalf("%+v", parts)
	}
	broken := []cloud.Part{{Name: "web", State: "0 of 1 running", Healthy: &no, Evidence: "exit code 7"}}
	if atRest(broken) || *broken[0].Healthy || broken[0].Evidence == "" {
		t.Fatalf("%+v", broken)
	}
}
