// SPDX-License-Identifier: Apache-2.0

package executor

// The operations on the user's AWS account that OpenTofu is not needed for: finding out what this computer has, signing in,
// reading the account, preparing it, and looking after what was deployed.

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"slices"
	"strings"
	"time"

	"go.uber.org/zap"

	"github.com/aws/aws-sdk-go-v2/aws"

	"github.com/parag8487/ForgeOps/agent/internal/cloud"
	"github.com/parag8487/ForgeOps/agent/internal/envelope"
	"github.com/parag8487/ForgeOps/agent/internal/iac"
	"github.com/parag8487/ForgeOps/agent/internal/telemetry"
)

// awsArgs says which account, and which of its deployments when it is about one.
type awsArgs struct {
	AWS             cloud.Login `json:"aws"`
	ProjectID       string      `json:"project_id"`
	EnvironmentName string      `json:"environment_name"`
	Directory       string      `json:"directory"`
	// ShowEverything asks AWS to list the whole account from now on.
	ShowEverything bool `json:"show_everything"`
	// Load and Costs are looked up besides, when they are asked for. AWS charges a cent for the costs.
	Load  bool `json:"load"`
	Costs bool `json:"costs"`
	// LogsOf is the address of the part whose log is wanted.
	LogsOf string `json:"logs_of"`
	// Action is restart, pause or resume.
	Action string `json:"action"`
}

const logLines = 400

func readAwsArgs(v *envelope.Verified) (awsArgs, error) {
	var args awsArgs
	if err := json.Unmarshal(v.Args(), &args); err != nil {
		return args, fmt.Errorf("%w: aws arguments: %v", ErrBadArgs, err)
	}
	return args, nil
}

// refused is a result and not an error, because what AWS says is what the user has to read.
func refused(err error) (Result, error) {
	return encoded("failed", map[string]any{"error": cloud.Explain(err), "denied": cloud.Denied(err)})
}

// ── this computer ────────────────────────────────────────────────────────────

// ToolsReport is what this computer has for building infrastructure.
type ToolsReport struct {
	Logins cloud.Logins `json:"logins"`
	// Tool is tofu or terraform, or empty. Good says that it is new enough to share a state safely.
	Tool    string `json:"tool"`
	Version string `json:"version"`
	Good    bool   `json:"good"`
	// CanInstall is the OpenTofu this agent would fetch, and HowToGetTheCLI what to do when the AWS CLI is missing or old.
	CanInstall     string `json:"can_install"`
	HowToGetTheCLI string `json:"how_to_get_the_cli"`
	Docker         bool   `json:"docker"`
}

func infrastructureTools(ctx context.Context, d *dispatcher, _ *envelope.Verified, _ ProgressSink) (Result, error) {
	report := ToolsReport{Logins: cloud.FindLogins(ctx), CanInstall: iac.Version, HowToGetTheCLI: cloud.HowToGetTheCLI()}
	config := iac.DefaultTofuConfig()
	config.OwnBinary = iac.OwnBinary(d.stateDir)
	runner := iac.NewTofuRunner(config, zap.NewNop(), telemetry.NoopTracer{})
	if tool, err := runner.Tool(); err == nil {
		report.Tool = tool
		if report.Version, err = runner.Release(ctx, os.TempDir()); err == nil {
			report.Good = iac.GoodForAWS(report.Version)
		}
	}
	report.Docker = newDelivery(d, deploymentArgs{}, deliverySpec{}, SinkFunc(nil)).needDocker(ctx) == nil
	return encoded("ok", report)
}

func toolsInstall(ctx context.Context, d *dispatcher, _ *envelope.Verified, sink ProgressSink) (Result, error) {
	path, err := iac.Install(ctx, d.stateDir, func(line string) { sink.Progress(50, string(OpToolsInstall), line) })
	if err != nil {
		return encoded("failed", map[string]any{"error": err.Error()})
	}
	return encoded("installed", map[string]any{"version": iac.Version, "path": path})
}

// ── the account ──────────────────────────────────────────────────────────────

func awsSignIn(ctx context.Context, _ *dispatcher, v *envelope.Verified, sink ProgressSink) (Result, error) {
	args, err := readAwsArgs(v)
	if err != nil {
		return Result{}, err
	}
	ctx, cancel := context.WithTimeout(ctx, timeoutSignIn-15*time.Second)
	defer cancel()
	sink.Progress(5, string(OpAwsSignIn), "opening the AWS sign-in in the browser of this computer")
	if err := cloud.SignIn(ctx, args.AWS.Region, func(line string) { sink.Progress(30, string(OpAwsSignIn), line) }); err != nil {
		return refused(err)
	}
	_, who, _, err := cloud.Login{Profile: cloud.OwnProfile}.Meet(ctx)
	if err != nil {
		return refused(err)
	}
	sink.Progress(100, string(OpAwsSignIn), "signed in as "+who.Who)
	return encoded("signed_in", map[string]any{"profile": cloud.OwnProfile, "identity": who})
}

func awsLook(ctx context.Context, _ *dispatcher, v *envelope.Verified, _ ProgressSink) (Result, error) {
	args, err := readAwsArgs(v)
	if err != nil {
		return Result{}, err
	}
	cfg, who, from, err := args.AWS.Meet(ctx)
	if err != nil {
		return refused(err)
	}
	return encoded("ok", cloud.Look(ctx, cfg, who, from))
}

func awsPrepare(ctx context.Context, _ *dispatcher, v *envelope.Verified, sink ProgressSink) (Result, error) {
	args, err := readAwsArgs(v)
	if err != nil {
		return Result{}, err
	}
	cfg, who, err := args.AWS.Open(ctx)
	if err != nil {
		return refused(err)
	}
	sink.Progress(30, string(OpAwsPrepare), "making the private bucket the state is kept in")
	bucket, err := cloud.PrepareState(ctx, cfg, who)
	if err != nil {
		return refused(err)
	}
	report := map[string]any{"account": who.Account, "state_bucket": bucket, "state_region": cfg.Region}
	if args.ShowEverything {
		sink.Progress(70, string(OpAwsPrepare), "asking AWS to list everything in the account")
		if err := cloud.ShowEverything(ctx, cfg); err != nil {
			report["not_everything"] = cloud.Explain(err)
		}
	}
	return encoded("prepared", report)
}

// ── what was deployed ────────────────────────────────────────────────────────

// Observed is how a deployment is doing now.
type Observed struct {
	Account string            `json:"account"`
	Region  string            `json:"region"`
	Parts   []cloud.Part      `json:"parts"`
	Others  map[string]int    `json:"others"`
	Outputs map[string]string `json:"outputs"`
	// Paused says that somebody stopped it. Then nothing here is a sign that something is wrong.
	Paused  bool   `json:"paused"`
	Address string `json:"address,omitempty"`
	// Answers is what the address says just now, and Silent why it says nothing.
	Answers    string      `json:"answers,omitempty"`
	Silent     string      `json:"silent,omitempty"`
	Bill       *cloud.Bill `json:"bill,omitempty"`
	Log        *string     `json:"log,omitempty"`
	Notes      []string    `json:"notes,omitempty"`
	ObservedAt string      `json:"observed_at"`
}

func (a awsArgs) state(ctx context.Context) (aws.Config, cloud.Identity, []byte, error) {
	cfg, who, err := a.AWS.Open(ctx)
	if err != nil {
		return cfg, who, nil, err
	}
	state, err := a.AWS.ReadState(ctx, cfg, cloud.StateKey(a.ProjectID, a.EnvironmentName, a.Directory))
	return cfg, who, state, err
}

func awsObserve(ctx context.Context, d *dispatcher, v *envelope.Verified, _ ProgressSink) (Result, error) {
	args, err := readAwsArgs(v)
	if err != nil {
		return Result{}, err
	}
	cfg, who, state, err := args.state(ctx)
	if errors.Is(err, cloud.ErrNothingThere) {
		return encoded("gone", map[string]any{"error": "There is nothing in this environment."})
	}
	if err != nil {
		return refused(err)
	}
	seen := Observed{Account: who.Account, Region: cfg.Region, Outputs: cloud.StateOutputs(state), ObservedAt: d.now().UTC().Format(time.RFC3339)}
	if args.LogsOf != "" {
		log, err := cloud.Logs(ctx, cfg, state, args.LogsOf, logLines)
		if err != nil {
			return refused(err)
		}
		seen.Log = &log
		return encoded("ok", seen)
	}
	if seen.Parts, seen.Others, err = cloud.Running(ctx, cfg, state); err != nil {
		return refused(err)
	}
	if args.Load {
		if err := cloud.Load(ctx, cfg, seen.Parts); err != nil {
			seen.Notes = append(seen.Notes, "How busy it was could not be read. "+cloud.Explain(err))
		}
	}
	if args.Costs {
		if bill, err := cloud.Costs(ctx, cfg, args.ProjectID, args.EnvironmentName); err != nil {
			seen.Notes = append(seen.Notes, "What it cost could not be read. "+cloud.Explain(err))
		} else {
			seen.Bill = &bill
		}
	}
	seen.Paused = atRest(seen.Parts)
	if seen.Address = addressAmong(seen.Outputs); strings.HasPrefix(seen.Address, "http") && !seen.Paused {
		if answer, err := cloud.Answers(ctx, seen.Address, 8*time.Second); err != nil {
			seen.Silent = err.Error()
		} else {
			seen.Answers = answer
		}
	}
	return encoded("ok", seen)
}

// atRest reports whether somebody has stopped what is running there. What was stopped is not broken, and neither is what has
// nothing to do because of it, such as a load balancer without a container behind it.
func atRest(parts []cloud.Part) bool {
	stopped := func(part cloud.Part) bool { return part.State == "paused" || part.State == "stopped" }
	if !slices.ContainsFunc(parts, stopped) {
		return false
	}
	for at := range parts {
		if stopped(parts[at]) {
			parts[at].State = "paused"
		}
		if one := &parts[at]; one.State == "paused" || one.Healthy != nil && !*one.Healthy {
			one.Healthy, one.Detail, one.Evidence = nil, "", ""
		}
	}
	return true
}

func awsAction(ctx context.Context, d *dispatcher, v *envelope.Verified, sink ProgressSink) (Result, error) {
	args, err := readAwsArgs(v)
	if err != nil {
		return Result{}, err
	}
	what := map[string]func(context.Context, aws.Config, []byte) ([]string, error){"restart": cloud.Restart, "pause": cloud.Pause, "resume": cloud.Resume}[args.Action]
	if what == nil {
		return Result{}, fmt.Errorf("%w: %q is not something that can be done here", ErrBadArgs, args.Action)
	}
	cfg, _, state, err := args.state(ctx)
	if err != nil {
		return refused(err)
	}
	say := func(percent int, line string) { sink.Progress(percent, string(OpAwsAction), line) }
	done, err := what(ctx, cfg, state)
	if err != nil {
		return refused(err)
	}
	if len(done) == 0 {
		return encoded("nothing", map[string]any{"error": "There is nothing here that could be " + map[string]string{"restart": "started again", "pause": "paused", "resume": "started"}[args.Action] + "."})
	}
	say(30, args.Action+": "+strings.Join(done, ", "))
	report := map[string]any{"done": done, "observed_at": d.now().UTC().Format(time.RFC3339)}
	if args.Action != "pause" {
		parts, err := cloud.Watch(ctx, cfg, state, 10*time.Minute, func(line string) { say(60, line) })
		if err != nil {
			return refused(err)
		}
		healthy := true
		for _, part := range parts {
			healthy = healthy && part.Healthy != nil && *part.Healthy
		}
		report["parts"], report["healthy"] = parts, healthy
	}
	return encoded("done", report)
}
