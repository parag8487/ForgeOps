// SPDX-License-Identifier: Apache-2.0

//go:build pretendaws

package executor

// A small shop, from an empty AWS account to an empty AWS account. AWS is played by scripts/ci/pretend_aws.py, which keeps
// the resources and really runs the containers. OpenTofu, its AWS provider, Docker and the registry are the real ones.
//
//	python scripts/ci/pretend_aws.py 15555 127.0.0.1:15000
//	PRETEND_AWS=http://127.0.0.1:15555 PRETEND_REGISTRY=127.0.0.1:15000 go test -tags pretendaws -run PretendAWS ./internal/executor

import (
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/parag8487/ForgeOps/agent/internal/cloud"
	"github.com/parag8487/ForgeOps/agent/internal/iac"
)

type told struct{ t *testing.T }

func (s told) Progress(percent int, stage, message string) {
	s.t.Logf("%3d %s: %s", percent, stage, message)
}

func TestAShopGoesToAWSAndBack_PretendAWS(t *testing.T) {
	aws, registry := os.Getenv("PRETEND_AWS"), os.Getenv("PRETEND_REGISTRY")
	if aws == "" || registry == "" {
		t.Fatal("PRETEND_AWS and PRETEND_REGISTRY say where scripts/ci/pretend_aws.py runs")
	}
	t.Setenv("AWS_ENDPOINT_URL", aws)
	t.Setenv("FORGEOPS_ECR_HOST", registry)
	t.Setenv("AWS_CONFIG_FILE", filepath.Join(t.TempDir(), "none"))
	t.Setenv("AWS_SHARED_CREDENTIALS_FILE", filepath.Join(t.TempDir(), "none"))
	through := &http.Client{Transport: &http.Transport{Proxy: func(*http.Request) (*url.URL, error) { return url.Parse(aws) }}}
	http.DefaultTransport.(*http.Transport).Proxy = func(r *http.Request) (*url.URL, error) {
		if strings.HasSuffix(r.URL.Hostname(), ".amazonaws.com") {
			return url.Parse(aws)
		}
		return nil, nil
	}

	root, state := t.TempDir(), os.Getenv("PRETEND_STATE")
	if state == "" {
		state = t.TempDir()
	}
	if err := os.CopyFS(root, os.DirFS("testdata/shop")); err != nil {
		t.Fatal(err)
	}
	d := &dispatcher{root: root, stateDir: state, secrets: newSecretEnvironment(), now: time.Now}
	say, ctx := told{t}, context.Background()
	login := cloud.Login{AccessKeyID: "PRETENDED", SecretAccessKey: "pretend", Region: "ap-south-1"}
	if _, err := iac.NewTofuRunner(iac.TofuConfig{BinaryPath: "tofu", OwnBinary: iac.OwnBinary(state)}, nil, nil).Tool(); err != nil {
		if _, err := iac.Install(ctx, state, func(line string) { t.Log(line) }); err != nil {
			t.Fatal(err)
		}
	}
	answer := func(address string) string {
		t.Helper()
		response, err := through.Get(address)
		if err != nil {
			t.Fatal(err)
		}
		defer func() { _ = response.Body.Close() }()
		body, _ := io.ReadAll(response.Body)
		return string(body)
	}

	// An account nobody has deployed to.
	if fresh, err := http.Post(aws+"/moto-api/reset", "", nil); err != nil {
		t.Fatal(err)
	} else {
		_ = fresh.Body.Close()
	}
	cfg, who, from, err := login.Meet(ctx)
	if err != nil {
		t.Fatal(cloud.Explain(err))
	}
	account := cloud.Look(ctx, cfg, who, from)
	if account.Region != "ap-south-1" || account.StateReady || len(account.Regions) < 10 || len(account.Prices) == 0 || account.DefaultVPC == "" {
		t.Fatalf("the account looks like %+v", account)
	}
	bucket, err := cloud.PrepareState(ctx, cfg, who)
	if err != nil {
		t.Fatal(cloud.Explain(err))
	}
	login.Account, login.StateBucket, login.StateRegion = who.Account, bucket, cfg.Region

	args := infrastructureArgs{Directory: "infra", ProjectID: "0b0b0000-1111", ProjectName: "Corner Shop", EnvironmentName: "production", AWS: &login,
		Images: []imageBuild{{Name: "web", Dockerfile: "Dockerfile", Context: "."}}, Environment: []string{"SESSION_SECRET"},
		Variables: map[string]string{"SESSION_SECRET": "twelve-chars"}, HealthTimeoutSeconds: 180}
	do := func(what func(context.Context, *dispatcher, infrastructureArgs, ProgressSink) (Result, error), wanted string) InfrastructureReport {
		t.Helper()
		result, err := what(ctx, d, args, say)
		if err != nil {
			t.Fatal(err)
		}
		var report InfrastructureReport
		if err := json.Unmarshal([]byte(result.Output), &report); err != nil {
			t.Fatal(err)
		}
		if result.Status != wanted {
			t.Fatalf("%s, wanted %s: %s: %s\n%s\n%v", result.Status, wanted, report.Phase, report.Error, report.Output, report.Logs)
		}
		return report
	}
	deploy := func(wanted string) (plan, made InfrastructureReport) {
		t.Helper()
		plan = do(planInfrastructure, "planned")
		args.PlanDigest = plan.PlanDigest
		return plan, do(applyInfrastructure, wanted)
	}

	// The first deployment: the plan says what is made and what it costs, and makes nothing. By hand, for ap-south-1 in
	// December 2026: 9.47 for a quarter of a CPU and half a gigabyte, 17.45 for the load balancer, and 3.65 for each of
	// the four public addresses.
	plan := do(planInfrastructure, "planned")
	if len(plan.Actions) != 11 || plan.Estimate == nil || plan.Estimate.Problem != "" || plan.Estimate.Monthly < 41 || plan.Estimate.Monthly > 42 {
		t.Fatalf("the plan is %+v with %+v", plan.Actions, plan.Estimate)
	}
	t.Logf("about $%.2f a month: %+v, not priced %v", plan.Estimate.Monthly, plan.Estimate.Costs, plan.Estimate.NotPriced)
	if again := cloud.Look(ctx, cfg, who, from); len(again.Clusters) != 0 {
		t.Fatal("something was made by a plan")
	}
	args.PlanDigest = plan.PlanDigest
	first := do(applyInfrastructure, "applied")
	if !first.Healthy || !strings.Contains(answer(first.Address), "version 1, secret of 12 letters") {
		t.Fatalf("%+v answers %q", first, answer(first.Address))
	}

	// Everything of it can be told from what else is in the account, and none of the secret is in the state.
	key := cloud.StateKey(args.ProjectID, args.EnvironmentName, "infra")
	kept, err := login.ReadState(ctx, cfg, key)
	if err != nil || strings.Contains(string(kept), "twelve-chars") {
		t.Fatalf("%v, or a secret is in the state", err)
	}
	mine := 0
	for _, one := range cloud.Look(ctx, cfg, who, from).Resources {
		if one.Project == args.ProjectID {
			mine++
		}
	}
	if mine < 5 {
		t.Fatalf("only %d resources carry the project's tag", mine)
	}
	if log, err := cloud.Logs(ctx, cfg, kept, "aws_ecs_service.web", 50); err != nil || !strings.Contains(log, "listening on 3000") {
		t.Fatalf("its log is %q %v", log, err)
	}

	// Another value: nothing in AWS is different, and the container has to read it.
	args.Variables["SESSION_SECRET"] = "a-longer-one-than-before"
	changed, second := deploy("applied")
	if len(changed.Actions) != 0 || strings.Join(changed.ChangedValues, "") != "SESSION_SECRET" || !changed.PlanHadChanges {
		t.Fatalf("the plan is %+v", changed)
	}
	if changed.MonthlyNow == nil || *changed.MonthlyNow != changed.Estimate.Monthly || changed.Estimate.Monthly != plan.Estimate.Monthly {
		t.Fatalf("nothing became bigger, and the price went from %v to %v", plan.Estimate.Monthly, changed.Estimate.Monthly)
	}
	if said := answer(second.Address); !strings.Contains(said, "secret of 24 letters") {
		t.Fatalf("it still runs with the old value: %q", said)
	}
	if nothing := do(planInfrastructure, "planned"); nothing.PlanHadChanges {
		t.Fatalf("nothing is different, and it says %+v", nothing.Actions)
	}

	// New code.
	code := filepath.Join(root, "server.js")
	source, _ := os.ReadFile(code)
	if err := os.WriteFile(code, []byte(strings.Replace(string(source), "version 1", "version 2", 1)), 0o600); err != nil {
		t.Fatal(err)
	}
	_, third := deploy("applied")
	if said := answer(third.Address); !strings.Contains(said, "version 2") || third.Images["web"] == first.Images["web"] {
		t.Fatalf("it answers %q from %v", said, third.Images)
	}

	// Code that does not start. AWS keeps trying, and what the program said has to reach whoever corrects it.
	if err := os.WriteFile(code, []byte(`console.error("cannot find the orders table"); process.exit(7)`), 0o600); err != nil {
		t.Fatal(err)
	}
	_, broken := deploy("degraded")
	if all, _ := json.Marshal(broken); broken.Healthy || !strings.Contains(string(all), "cannot find the orders table") || !strings.Contains(string(all), "exit code 7") {
		t.Fatalf("nobody could find the reason in %s", all)
	}

	// Back to the version that worked, which is still in the registry.
	args.Versions = map[string]string{"web": third.Images["web"]}
	_, back := deploy("applied")
	if said := answer(back.Address); !strings.Contains(said, "version 2") {
		t.Fatalf("it answers %q", said)
	}
	args.Versions = nil

	// Over the weekend.
	kept, _ = login.ReadState(ctx, cfg, key)
	if done, err := cloud.Pause(ctx, cfg, kept); err != nil || len(done) != 1 {
		t.Fatalf("%v %v", done, err)
	}
	if parts, _, _ := cloud.Running(ctx, cfg, kept); parts[0].State != "paused" {
		t.Fatalf("%+v", parts)
	}
	if done, err := cloud.Resume(ctx, cfg, kept); err != nil || len(done) != 1 {
		t.Fatalf("%v %v", done, err)
	}
	if _, err := cloud.Watch(ctx, cfg, kept, time.Minute, func(line string) { t.Log(line) }); err != nil {
		t.Fatal(err)
	}

	// And gone.
	args.Destroy = true
	gone, _ := deploy("destroyed")
	for _, action := range gone.Actions {
		if action.Action != "delete" {
			t.Fatalf("%+v", action)
		}
	}
	after := cloud.Look(ctx, cfg, who, from)
	for _, one := range after.Resources {
		if one.Project == args.ProjectID {
			t.Errorf("left behind: %s", one.ARN)
		}
	}
	if left, err := cloud.KeepValues(ctx, cfg, cloud.ValuesPath("Corner Shop-0b0b0000", "production"), args.Variables, false); err != nil || len(left) != 1 {
		t.Errorf("its values are still there: %v %v", left, err)
	}

	// Somebody has deleted the bucket with the state. That is said, and nothing is made a second time.
	args.Destroy, args.AWS.StateBucket = false, "forgeops-state-that-is-gone"
	lost, err := planInfrastructure(ctx, d, args, say)
	if err != nil || lost.Status != "failed" || !strings.Contains(lost.Output, "forgeops-state-that-is-gone is gone") {
		t.Fatalf("%v %+v", err, lost)
	}
}
