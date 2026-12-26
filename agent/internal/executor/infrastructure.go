// SPDX-License-Identifier: Apache-2.0

package executor

// `iac.plan` and `iac.apply`: a project's own infrastructure, worked out first and made after somebody said yes to it.
//
// TWO OPERATIONS, BECAUSE NOBODY CAN AGREE TO WHAT THEY HAVE NOT SEEN. A plan changes nothing. It says what would be
// created, changed and deleted, and what that costs. The apply names the digest of the plan somebody saw, and carries out
// that saved plan and no other, so what was agreed to and what is done are the same computation. OpenTofu itself refuses a
// saved plan when the infrastructure has moved since.

import (
	"cmp"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"sort"
	"strings"
	"time"

	"github.com/aws/aws-sdk-go-v2/aws"
	"go.uber.org/zap"

	"github.com/parag8487/ForgeOps/agent/internal/cloud"
	"github.com/parag8487/ForgeOps/agent/internal/envelope"
	"github.com/parag8487/ForgeOps/agent/internal/iac"
	"github.com/parag8487/ForgeOps/agent/internal/telemetry"
)

// ErrIacWorkdirOutsideRoot refuses a workdir outside the workspace root.
var ErrIacWorkdirOutsideRoot = errors.New("executor: the module directory is outside the workspace root")

// infrastructureArgs is one module of a project, for one environment.
//
// NO `lock` FIELD and no `auto_approve` field. Both would be a caller's route to disabling a protection.
type infrastructureArgs struct {
	// Relative to the workspace root, or absolute and beneath it. Empty means the root.
	Directory string `json:"directory"`
	// `-var-file` paths, resolved relative to the module directory by OpenTofu itself.
	VarFiles []string `json:"var_files"`
	// `-target` addresses. A real recovery sometimes needs one, and the report says that it was used.
	Target          []string `json:"target"`
	ProjectID       string   `json:"project_id"`
	ProjectName     string   `json:"project_name"`
	EnvironmentName string   `json:"environment_name"`
	// Environment names the values the module or the application needs. Variables are those ForgeOps keeps.
	Environment []string          `json:"environment"`
	Variables   map[string]string `json:"variables"`
	// AWS is how to sign in, for a module that goes there.
	AWS *cloud.Login `json:"aws"`
	// Images are built from this project for it. Versions are images that are there already, by the same names: an earlier
	// deployment's, to go back to.
	Images   []imageBuild      `json:"images"`
	Versions map[string]string `json:"versions"`
	// Sites are websites whose files are sent to a bucket the module made.
	Sites []siteUpload `json:"sites"`
	// Destroy is for taking everything down.
	Destroy bool `json:"destroy"`
	// PlanDigest is the plan that was agreed to. An apply without one is refused.
	PlanDigest           string `json:"plan_digest"`
	HealthTimeoutSeconds int    `json:"health_timeout_seconds"`
}

// siteUpload is a website: a directory of the project, or one in an image that builds it.
type siteUpload struct {
	Directory  string `json:"directory"`
	Dockerfile string `json:"dockerfile"`
	Context    string `json:"context"`
	Path       string `json:"path"`
	// Bucket and Distribution are the names of the module's outputs that hold them.
	Bucket       string `json:"bucket"`
	Distribution string `json:"distribution"`
}

// PlannedAction is what will happen to one resource.
type PlannedAction struct {
	Address string `json:"address"`
	Type    string `json:"type"`
	// Action is create, update, replace or delete.
	Action string `json:"action"`
	// Changes names the settings that differ. Their values stay here: some of them are secret.
	Changes []string `json:"changes,omitempty"`
}

// InfrastructureReport is what both operations report.
type InfrastructureReport struct {
	Kind        string `json:"kind"`
	Directory   string `json:"directory"`
	Environment string `json:"environment_name,omitempty"`
	// Tool is `tofu` or `terraform`.
	Tool string `json:"tool,omitempty"`
	// Phase and Error say where and why it stopped, the same way a container's delivery does. Output is the tool's own words.
	Phase  string            `json:"phase,omitempty"`
	Error  string            `json:"error,omitempty"`
	Output string            `json:"output,omitempty"`
	Logs   map[string]string `json:"logs,omitempty"`

	// The plan.
	PlanDigest     string          `json:"plan_digest,omitempty"`
	PlanHadChanges bool            `json:"plan_had_changes"`
	Actions        []PlannedAction `json:"actions,omitempty"`
	// ChangedValues are the names of the values that are new or different since the last deployment.
	ChangedValues []string        `json:"changed_values,omitempty"`
	Estimate      *cloud.Estimate `json:"estimate,omitempty"`
	// MonthlyNow is what the same module costs as it is.
	MonthlyNow *float64          `json:"monthly_now,omitempty"`
	Images     map[string]string `json:"images,omitempty"`
	Destroys   bool              `json:"destroys,omitempty"`

	// The apply. Applied is the exit status, not a phrase matched in the output.
	Applied bool `json:"applied"`
	// LockHeld says that another operation held the state, the one failure that is resolved by waiting.
	LockHeld      bool  `json:"lock_held,omitempty"`
	StateSerial   int64 `json:"state_serial,omitempty"`
	ResourceCount int   `json:"resource_count"`
	Targeted      bool  `json:"targeted,omitempty"`
	// Outputs are the module's own, without the sensitive ones. Address is the one that says where it can be reached.
	Outputs map[string]string `json:"outputs,omitempty"`
	Address string            `json:"address,omitempty"`
	// Healthy is whether what was made really runs. Parts are the resources that decide it.
	Healthy   bool             `json:"healthy"`
	Workloads []WorkloadHealth `json:"workloads,omitempty"`
	Parts     []cloud.Part     `json:"parts,omitempty"`

	Account    string `json:"account,omitempty"`
	Region     string `json:"region,omitempty"`
	ObservedAt string `json:"observed_at"`
}

const (
	iacSummaryLines = 120
	// planLife is how long a plan may wait for its yes. Prices, images and the infrastructure move on.
	planLife = 24 * time.Hour
)

func iacPlan(ctx context.Context, d *dispatcher, v *envelope.Verified, sink ProgressSink) (Result, error) {
	var args infrastructureArgs
	if err := json.Unmarshal(v.Args(), &args); err != nil {
		return Result{}, fmt.Errorf("%w: iac plan arguments: %v", ErrBadArgs, err)
	}
	return planInfrastructure(ctx, d, args, sink)
}

func iacApply(ctx context.Context, d *dispatcher, v *envelope.Verified, sink ProgressSink) (Result, error) {
	var args infrastructureArgs
	if err := json.Unmarshal(v.Args(), &args); err != nil {
		return Result{}, fmt.Errorf("%w: iac apply arguments: %v", ErrBadArgs, err)
	}
	return applyInfrastructure(ctx, d, args, sink)
}

// infrastructure is one plan or one apply in progress.
type infrastructure struct {
	delivery
	args    infrastructureArgs
	runner  *iac.TofuRunner
	workdir string
	// data is the agent's own directory for this module and environment: providers, and the plan that waits for its yes.
	data   string
	config iac.TofuConfig
	report InfrastructureReport

	cfg aws.Config
	who cloud.Identity
	key string
	// close ends what was opened for the tool.
	close func()
}

// savedPlan is what has to be remembered beside a plan until somebody says yes.
type savedPlan struct {
	Digest  string            `json:"digest"`
	Made    time.Time         `json:"made"`
	Images  map[string]string `json:"images"`
	Destroy bool              `json:"destroy"`
	Changes bool              `json:"changes"`
}

// openInfrastructure settles everything both operations need. What goes wrong is a RESULT, with the phase and the tool's own
// words, because the next attempt is made from them.
func openInfrastructure(ctx context.Context, d *dispatcher, args infrastructureArgs, stage Operation, sink ProgressSink) (x *infrastructure, stopped *Result, err error) {
	workdir, err := resolveModuleDirectory(d.root, args.Directory)
	if err != nil {
		return nil, nil, err
	}
	x = &infrastructure{
		delivery: *newDelivery(d, deploymentArgs{ProjectID: args.ProjectID, Variables: args.Variables, HealthTimeoutSeconds: args.HealthTimeoutSeconds},
			deliverySpec{Environment: args.Environment}, sink),
		args: args, workdir: workdir, close: func() {},
		report: InfrastructureReport{Kind: "opentofu", Directory: relativeOrSelf(d.root, workdir), Environment: args.EnvironmentName, Targeted: len(args.Target) > 0, Destroys: args.Destroy},
	}
	x.stage = string(stage)
	stop := func(phase, message string) (*infrastructure, *Result, error) {
		result, err := x.stopped(phase, message, nil, nil)
		return x, &result, err
	}
	if missing := x.useVariables(); len(missing) > 0 && !args.Destroy {
		return stop("configuration", missingVariables(missing))
	}
	config := x.configuration(args.Environment)
	x.data = filepath.Join(d.stateDir, "iac", cloud.Slug(args.ProjectID), cloud.Slug(nonEmpty(args.EnvironmentName, "default")), nonEmpty(cloud.Slug(x.report.Directory), "root"))
	config.DataDir, config.OwnBinary = filepath.Join(x.data, "terraform"), iac.OwnBinary(d.stateDir)
	config.PluginCacheDir = filepath.Join(d.stateDir, "iac", "providers")
	if err := errors.Join(os.MkdirAll(x.data, 0o700), os.MkdirAll(config.PluginCacheDir, 0o700)); err != nil {
		return nil, nil, err
	}
	if args.AWS != nil {
		x.say(3, "signing in to AWS")
		if x.cfg, x.who, err = args.AWS.Open(ctx); err != nil {
			return stop("account", cloud.Explain(err))
		}
		if args.AWS.StateBucket == "" {
			return stop("account", "There is no place for what OpenTofu has to remember. Prepare the account where you connected it, and deploy again.")
		}
		if args.AWS.StateGone(ctx, x.cfg) {
			return stop("infrastructure state", "The bucket "+args.AWS.StateBucket+" is gone. ForgeOps remembered in it what it made in this account, so it "+
				"would make everything a second time. Look in the AWS console what is left of this project and delete it there. Then open the account under "+
				"Integrations, press Look again, and make the bucket again.")
		}
		login, end, err := cloud.Lend(ctx, x.cfg, x.data)
		if err != nil {
			return stop("account", cloud.Explain(err))
		}
		x.close = end
		x.report.Account, x.report.Region = x.who.Account, x.cfg.Region
		x.key = cloud.StateKey(args.ProjectID, args.EnvironmentName, x.report.Directory)
		config.Env = append(config.Env, login...)
		config.Env = append(config.Env, "TF_AWS_DEFAULT_TAGS_"+cloud.ProjectTag+"="+args.ProjectID, "TF_AWS_DEFAULT_TAGS_"+cloud.EnvironmentTag+"="+args.EnvironmentName,
			"TF_VAR_secrets_path="+x.valuesPath(), "TF_VAR_region="+x.cfg.Region)
	}
	config.Env = append(config.Env, "TF_VAR_name="+cloud.Slug(nonEmpty(args.ProjectName, args.ProjectID)), "TF_VAR_environment="+cloud.Slug(args.EnvironmentName))
	if args.Destroy {
		// Nothing is built in order to delete it, and OpenTofu still wants every variable to have a value.
		for _, image := range args.Images {
			config.Env = append(config.Env, imageVariable(image.Name)+"=taken/down:now")
		}
	}
	x.runner = x.newRunner(config)
	if x.report.Tool, err = x.runner.Tool(); err != nil {
		return stop("tool", "OpenTofu is not installed on this computer. ForgeOps can install it for you, or get it from "+
			"https://opentofu.org/docs/intro/install/.")
	}
	if args.AWS != nil {
		if version, err := x.runner.Release(ctx, workdir); err == nil && !iac.GoodForAWS(version) {
			return stop("tool", fmt.Sprintf("The %s on this computer is %s, and it has to be 1.11 or newer to keep two deployments from changing the same "+
				"thing at once, and passwords out of its notes. ForgeOps can install OpenTofu %s for its own use.", x.report.Tool, version, iac.Version))
		}
	}
	return x, nil, nil
}

func (x *infrastructure) newRunner(config iac.TofuConfig) *iac.TofuRunner {
	x.config = config
	runner := iac.NewTofuRunner(config, zap.NewNop(), telemetry.NoopTracer{})
	runner.SetSink(func(stream, line string) {
		line = strings.TrimSpace(line)
		// A plan is written out setting by setting, hundreds of lines of it. What it comes to is reported in a form that can
		// be read, so only what shows that it is moving, or that something is wrong, is passed on.
		if line == "" || x.stage == string(OpIacPlan) && stream == "stdout" && !movingLine.MatchString(line) {
			return
		}
		x.sink.Progress(60, x.stage, x.masked(line))
	})
	return runner
}

var movingLine = regexp.MustCompile(`: (Reading|Still reading|Refreshing state|Destroying|Creating|Modifying)|^(- (Finding|Installing|Installed|Using)|Initializing)`)

func (x *infrastructure) valuesPath() string {
	return cloud.ValuesPath(nonEmpty(x.args.ProjectName, "project")+"-"+x.args.ProjectID[:min(8, len(x.args.ProjectID))], x.args.EnvironmentName)
}

var notInAVariable = regexp.MustCompile(`[^a-z0-9_]+`)

// imageVariable is the module's variable for an image: `variable "image_web"`.
func imageVariable(name string) string {
	return "TF_VAR_image_" + notInAVariable.ReplaceAllString(strings.ToLower(name), "_")
}

// ── iac.plan ─────────────────────────────────────────────────────────────────

func planInfrastructure(ctx context.Context, d *dispatcher, args infrastructureArgs, sink ProgressSink) (Result, error) {
	x, stopped, err := openInfrastructure(ctx, d, args, OpIacPlan, sink)
	if x != nil {
		defer func() { x.close() }()
	}
	if err != nil || stopped != nil {
		return orZero(stopped), err
	}
	if stopped, err := x.initialise(ctx); err != nil || stopped != nil {
		return orZero(stopped), err
	}
	if !args.Destroy {
		// A mistake in the module is found in seconds. Building what it runs can take minutes, so that comes after it.
		if stopped, err := x.validate(ctx); err != nil || stopped != nil {
			return orZero(stopped), err
		}
		if stopped, err := x.buildAll(ctx); err != nil || stopped != nil {
			return orZero(stopped), err
		}
	}
	x.say(40, "working out what has to change")
	planFile := filepath.Join(x.data, "plan")
	plan, err := x.runner.Plan(ctx, x.workdir, iac.PlanOptions{Lock: true, VarFiles: args.VarFiles, Target: args.Target, Destroy: args.Destroy, Out: planFile})
	if err != nil {
		return x.stopped("infrastructure plan", err.Error(), nil, nil)
	}
	if plan.ExitCode != 0 && plan.ExitCode != 2 {
		x.report.LockHeld = iac.MentionsStateLock(append(plan.Stderr, plan.Stdout...))
		return x.stopped("infrastructure plan", "the module could not be planned", plan.Stdout, plan.Stderr)
	}
	x.report.Actions = plannedActions(plan.PlanJSON)
	saved := savedPlan{Made: x.d.now(), Images: x.report.Images, Destroy: args.Destroy, Changes: plan.HasChanges}
	if args.AWS != nil {
		x.say(75, "looking up what that costs in %s", x.cfg.Region)
		prices := cloud.NewPrices(x.cfg)
		after := cloud.EstimatePlan(ctx, prices, plan.PlanJSON)
		x.report.Estimate = &after
		if before, ok := priorState(plan.PlanJSON); ok && after.Problem == "" {
			now := cloud.EstimatePlan(ctx, prices, before).Monthly
			x.report.MonthlyNow = &now
		}
		if !args.Destroy {
			if x.report.ChangedValues, err = cloud.KeepValues(ctx, x.cfg, x.valuesPath(), x.applicationValues(), false); err != nil {
				return x.stopped("values", cloud.Explain(err), nil, nil)
			}
		}
	}
	x.report.PlanHadChanges = plan.HasChanges || len(x.report.ChangedValues) > 0
	body, err := os.ReadFile(planFile) //nolint:gosec // the agent's own file
	if err != nil {
		return Result{}, err
	}
	sum := sha256.Sum256(body)
	saved.Digest = hex.EncodeToString(sum[:])
	x.report.PlanDigest = saved.Digest
	if err := x.remember(saved); err != nil {
		return Result{}, err
	}
	x.say(100, "%s", x.inWords())
	return x.result("planned")
}

func (x *infrastructure) inWords() string {
	count := map[string]int{}
	for _, action := range x.report.Actions {
		count[action.Action]++
	}
	var told []string
	for _, one := range [][2]string{{"create", "to create"}, {"update", "to change"}, {"replace", "to replace"}, {"delete", "to delete"}} {
		if count[one[0]] > 0 {
			told = append(told, fmt.Sprintf("%d %s", count[one[0]], one[1]))
		}
	}
	text := strings.Join(told, ", ")
	if text == "" {
		text = "nothing has to change"
	}
	if len(x.report.ChangedValues) > 0 && x.report.MonthlyNow != nil {
		text += ", and there is another value for " + strings.Join(x.report.ChangedValues, ", ")
	}
	if x.report.Estimate != nil && x.report.Estimate.Problem == "" {
		text += fmt.Sprintf(". About $%.2f a month", x.report.Estimate.Monthly)
	}
	return text
}

// buildAll builds everything that is made from the project's code, before anything is paid for, and gives each image the
// name it will have in the registry. Nothing is sent anywhere yet: the name is made from the content.
func (x *infrastructure) buildAll(ctx context.Context) (*Result, error) {
	stop := func(phase, message, output string) (*Result, error) {
		result, err := x.stopped(phase, message, strings.Split(output, "\n"), nil)
		return &result, err
	}
	var registry *cloud.Registry
	if x.args.AWS != nil {
		registry = cloud.NewRegistry(x.cfg, x.who)
	}
	x.report.Images = map[string]string{}
	for name, image := range x.args.Versions {
		if registry != nil && strings.HasPrefix(image, registry.Host+"/") {
			if there, err := registry.Has(ctx, image); err == nil && !there {
				return stop("image", "The version of "+name+" to go back to is not in the registry any more. It keeps the last twenty.", "")
			}
		}
		x.report.Images[name] = image
	}
	wanted := []imageBuild{}
	for _, image := range x.args.Images {
		if x.report.Images[image.Name] == "" {
			wanted = append(wanted, image)
		}
	}
	built := 0
	for _, site := range x.args.Sites {
		if site.Dockerfile != "" {
			built++
		}
	}
	if len(wanted)+built > 0 {
		if down := x.needDocker(ctx); down != nil {
			return stop("docker", "Docker is not running on this computer, and the code has to be built with it.", down.Output)
		}
		if full := x.noRoom(); full != "" {
			return stop("docker", full, "")
		}
	}
	for _, image := range wanted {
		if registry == nil {
			return stop("image build", "There is no registry to keep "+image.Name+" in. Connect the account this goes to.", "")
		}
		local, id, output, err := x.buildFor(ctx, image)
		if err != nil {
			return nil, err
		}
		if id == "" {
			return stop("image build", "the image "+image.Name+" could not be built from "+image.Dockerfile, output)
		}
		target := registry.Image(nonEmpty(x.args.ProjectName, x.args.ProjectID), image.Name, id)
		if tagged, err := x.delivery.runner.Run(ctx, "docker", "tag", local, target); err != nil || !tagged.Passed {
			return stop("image build", "the image "+image.Name+" could not be named", withError(tagged, err).Output)
		}
		x.report.Images[image.Name] = target
	}
	for _, site := range x.args.Sites {
		if site.Dockerfile == "" {
			continue
		}
		if _, id, output, err := x.buildFor(ctx, siteImage(site)); err != nil || id == "" {
			if err != nil {
				return nil, err
			}
			return stop("image build", "the website could not be built from "+site.Dockerfile, output)
		}
	}
	config := x.config
	config.Env = slices.Clone(config.Env)
	for name, image := range x.report.Images {
		config.Env = append(config.Env, imageVariable(name)+"="+image)
	}
	x.runner = x.newRunner(config)
	return nil, nil
}

func siteImage(site siteUpload) imageBuild {
	return imageBuild{Name: "site", Dockerfile: site.Dockerfile, Context: site.Context}
}

// buildFor builds one image and returns its local name and the identity of its content. Attestations are left out: they
// differ between two builds of the same code, and Lambda refuses images that carry them.
func (x *infrastructure) buildFor(ctx context.Context, image imageBuild) (local, id, output string, err error) {
	dockerfile, _, err := x.d.resolveTarget(image.Dockerfile)
	if err != nil {
		return "", "", "", err
	}
	local = "forgeops-" + sanitizeComposeProject(nonEmpty(x.args.ProjectName, x.args.ProjectID)+"-"+image.Name) + ":latest"
	more := []string{"--provenance=false", "--sbom=false"}
	if image.Platform != "" {
		more = append(more, "--platform", image.Platform)
	}
	outcome, buildErr := x.build(ctx, dockerfile, image.Context, local, more...)
	if buildErr != nil || !outcome.Passed {
		return local, "", withError(outcome, buildErr).Output, nil
	}
	inspected, err := x.delivery.runner.Run(ctx, "docker", "image", "inspect", "--format", "{{.Id}}", local)
	if err != nil || !inspected.Passed {
		return local, "", withError(inspected, err).Output, nil
	}
	return local, strings.TrimSpace(inspected.Output), "", nil
}

func (x *infrastructure) initialise(ctx context.Context) (*Result, error) {
	x.say(30, "fetching the providers of %s", x.report.Directory)
	var backend []string
	if x.args.AWS != nil {
		backend = x.args.AWS.Backend(x.key)
	}
	locks := filepath.Join(x.d.stateDir, "iac", "locks")
	known := iac.UseKnownProviders(x.workdir, locks)
	initialised, err := x.runner.Init(ctx, x.workdir, backend...)
	if err == nil && initialised.ExitCode != 0 && known {
		// This module may want other versions than the ones that are here already.
		iac.ForgetLock(x.workdir)
		initialised, err = x.runner.Init(ctx, x.workdir, backend...)
	}
	if err != nil {
		result, err := x.stopped("infrastructure init", err.Error(), nil, nil)
		return &result, err
	}
	if initialised.ExitCode != 0 {
		result, err := x.stopped("infrastructure init", "the providers or the state backend could not be set up", initialised.Stdout, initialised.Stderr)
		return &result, err
	}
	iac.RememberProviders(x.workdir, locks)
	return nil, nil
}

func (x *infrastructure) validate(ctx context.Context) (*Result, error) {
	checked, err := x.runner.Validate(ctx, x.workdir)
	if err != nil {
		result, err := x.stopped("infrastructure validate", err.Error(), nil, nil)
		return &result, err
	}
	if checked.ExitCode == 0 {
		return nil, nil
	}
	said := mistakes(checked.Diagnostics)
	if said == nil {
		said = checked.Stdout
	}
	result, err := x.stopped("infrastructure validate", "the module has a mistake in it", said, checked.Stderr)
	return &result, err
}

// mistakes puts the errors of `tofu validate -json` into the words the tool uses without `-json`, line and code included.
func mistakes(document json.RawMessage) []string {
	var found struct {
		Diagnostics []struct {
			Severity, Summary, Detail string
			Range                     *struct {
				Filename string
				Start    struct{ Line int }
			}
			Snippet *struct{ Context, Code string }
		}
	}
	if json.Unmarshal(document, &found) != nil {
		return nil
	}
	var lines []string
	for _, one := range found.Diagnostics {
		if one.Severity != "error" {
			continue
		}
		lines = append(lines, "Error: "+one.Summary)
		if one.Range != nil {
			where := fmt.Sprintf("  on %s line %d", one.Range.Filename, one.Range.Start.Line)
			if one.Snippet != nil && one.Snippet.Context != "" {
				where += ", in " + one.Snippet.Context
			}
			lines = append(lines, where+":")
			if one.Snippet != nil {
				lines = append(lines, fmt.Sprintf("  %d: %s", one.Range.Start.Line, one.Snippet.Code))
			}
		}
		lines = append(lines, strings.Split(one.Detail, "\n")...)
	}
	return lines
}

func plannedActions(document []byte) []PlannedAction {
	var plan struct {
		Changes []struct {
			Address string `json:"address"`
			Mode    string `json:"mode"`
			Type    string `json:"type"`
			Change  struct {
				Actions []string                   `json:"actions"`
				Before  map[string]json.RawMessage `json:"before"`
				After   map[string]json.RawMessage `json:"after"`
				Unknown map[string]json.RawMessage `json:"after_unknown"`
			} `json:"change"`
		} `json:"resource_changes"`
	}
	actions := []PlannedAction{}
	if json.Unmarshal(document, &plan) != nil {
		return actions
	}
	for _, one := range plan.Changes {
		action := PlannedAction{Address: one.Address, Type: one.Type}
		switch what := strings.Join(one.Change.Actions, " "); {
		case one.Mode == "data" || what == "no-op" || what == "read" || what == "":
			continue
		case strings.Contains(what, " "):
			action.Action = "replace"
		default:
			action.Action = what
		}
		if action.Action == "update" || action.Action == "replace" {
			for name, before := range one.Change.Before {
				_, unknown := one.Change.Unknown[name]
				if unknown && string(one.Change.Unknown[name]) == "true" || string(one.Change.After[name]) != string(before) && !unknown {
					action.Changes = append(action.Changes, name)
				}
			}
			sort.Strings(action.Changes)
		}
		actions = append(actions, action)
	}
	return actions
}

// priorState is the state before the plan in the shape of one after it, so both are priced the same way. Before the first
// deployment there is none, although what the module only looks up is in there already.
func priorState(document []byte) ([]byte, bool) {
	var plan struct {
		Prior struct {
			Values json.RawMessage `json:"values"`
		} `json:"prior_state"`
		Configuration json.RawMessage `json:"configuration"`
	}
	var before struct {
		Root stateModule `json:"root_module"`
	}
	if json.Unmarshal(document, &plan) != nil || json.Unmarshal(plan.Prior.Values, &before) != nil || !before.Root.hasMade() || len(plan.Configuration) == 0 {
		return nil, false
	}
	return []byte(`{"planned_values":` + string(plan.Prior.Values) + `,"configuration":` + string(plan.Configuration) + `}`), true
}

type stateModule struct {
	Resources []struct {
		Mode string `json:"mode"`
	} `json:"resources"`
	Children []stateModule `json:"child_modules"`
}

// hasMade reports whether anything in it was made by a deployment.
func (m stateModule) hasMade() bool {
	for _, one := range m.Resources {
		if one.Mode == "managed" {
			return true
		}
	}
	return slices.ContainsFunc(m.Children, stateModule.hasMade)
}

func (x *infrastructure) remember(plan savedPlan) error {
	encoded, err := json.Marshal(plan)
	if err != nil {
		return err
	}
	return os.WriteFile(filepath.Join(x.data, "plan.json"), encoded, 0o600)
}

// ── iac.apply ────────────────────────────────────────────────────────────────

func applyInfrastructure(ctx context.Context, d *dispatcher, args infrastructureArgs, sink ProgressSink) (Result, error) {
	x, stopped, err := openInfrastructure(ctx, d, args, OpIacApply, sink)
	if x != nil {
		defer func() { x.close() }()
	}
	if err != nil || stopped != nil {
		return orZero(stopped), err
	}
	planFile := filepath.Join(x.data, "plan")
	saved, why := x.agreedPlan(planFile)
	if why != "" {
		return x.stopped("plan", why, nil, nil)
	}
	// It holds every value, secrets included, and is good for one apply.
	defer func() { _, _ = os.Remove(planFile), os.Remove(filepath.Join(x.data, "plan.json")) }()
	x.report.Images, x.report.Destroys, x.report.PlanDigest, x.report.PlanHadChanges = saved.Images, saved.Destroy, saved.Digest, saved.Changes
	changed := x.d.now()
	if args.AWS != nil && !saved.Destroy {
		if stopped, err := x.sendImages(ctx, saved.Images); err != nil || stopped != nil {
			return orZero(stopped), err
		}
		if x.report.ChangedValues, err = cloud.KeepValues(ctx, x.cfg, x.valuesPath(), x.applicationValues(), true); err != nil {
			return x.stopped("values", cloud.Explain(err), nil, nil)
		}
	}
	if saved.Changes {
		x.say(35, "carrying out the plan")
		applied, err := x.runner.Apply(ctx, x.workdir, iac.ApplyOptions{PlanFile: planFile})
		if err != nil {
			return x.stopped("infrastructure apply", err.Error(), nil, nil)
		}
		x.report.LockHeld = applied.LockHeld
		x.report.Output = x.masked(lastLines(append(applied.Stdout, applied.Stderr...), iacSummaryLines))
		if !applied.Applied {
			x.explainFrom(ctx)
			return x.stopped("infrastructure apply", "not everything could be made", applied.Stdout, applied.Stderr)
		}
	} else {
		x.report.Output = "The infrastructure was already as described, so nothing was changed."
	}
	x.report.Applied = true
	if saved.Destroy {
		return x.gone(ctx)
	}
	state, err := x.runner.PullState(ctx, x.workdir)
	if err != nil {
		return x.stopped("infrastructure state", err.Error(), nil, nil)
	}
	return x.finishInfrastructure(ctx, state, changed)
}

// agreedPlan finds the plan somebody said yes to, or says why there is none.
func (x *infrastructure) agreedPlan(planFile string) (savedPlan, string) {
	const again = " Work it out again, and look at it once more."
	var saved savedPlan
	encoded, err := os.ReadFile(filepath.Join(x.data, "plan.json"))
	if err != nil || json.Unmarshal(encoded, &saved) != nil {
		return saved, "There is no plan on this computer that was agreed to." + again
	}
	body, err := os.ReadFile(planFile) //nolint:gosec // the agent's own file
	sum := sha256.Sum256(body)
	switch {
	case err != nil:
		return saved, "The plan is gone." + again
	case x.args.PlanDigest == "" || x.args.PlanDigest != saved.Digest || hex.EncodeToString(sum[:]) != saved.Digest:
		return saved, "This is not the plan that was agreed to." + again
	case x.d.now().Sub(saved.Made) > planLife:
		return saved, "The plan is more than a day old." + again
	}
	return saved, ""
}

// sendImages puts the images into the user's own registry. One that is there already is not sent again.
func (x *infrastructure) sendImages(ctx context.Context, images map[string]string) (*Result, error) {
	if len(images) == 0 {
		return nil, nil
	}
	stop := func(message, output string) (*Result, error) {
		result, err := x.stopped("image delivery", message, strings.Split(output, "\n"), nil)
		return &result, err
	}
	registry := cloud.NewRegistry(x.cfg, x.who)
	home, forget := "", func() {}
	defer func() { forget() }()
	names := make([]string, 0, len(images))
	for name := range images {
		names = append(names, name)
	}
	sort.Strings(names)
	for _, name := range names {
		image := images[name]
		if !strings.HasPrefix(image, registry.Host+"/") {
			continue
		}
		there, err := registry.Prepare(ctx, image, map[string]string{cloud.ProjectTag: x.args.ProjectID})
		if err != nil {
			return stop("the registry could not be prepared for "+name+": "+cloud.Explain(err), "")
		}
		if there {
			x.say(15, "%s is in the registry already", name)
			continue
		}
		if home == "" {
			user, password, err := registry.Password(ctx)
			if err != nil {
				return stop("the registry did not let us in: "+cloud.Explain(err), "")
			}
			if home, forget, err = dockerSignedIn(registry.Host, user, password); err != nil {
				return nil, err
			}
		}
		x.say(15, "sending %s to the registry", name)
		if sent, err := x.run(ctx, 20, "docker", "--config", home, "push", image); err != nil || !sent.Passed {
			return stop("the image "+name+" could not be sent to the registry", withError(sent, err).Output)
		}
	}
	return nil, nil
}

// finishInfrastructure does what a module cannot do itself, and then looks whether it all works.
func (x *infrastructure) finishInfrastructure(ctx context.Context, state []byte, changed time.Time) (Result, error) {
	x.report.Outputs = cloud.StateOutputs(state)
	x.report.Address = addressAmong(x.report.Outputs)
	x.report.StateSerial, x.report.ResourceCount = stateFacts(state)
	if x.args.AWS == nil {
		x.report.Healthy = true
		x.say(100, "done%s", prefixed(": ", x.report.Address, ""))
		return x.result("applied")
	}
	for _, site := range x.args.Sites {
		if stopped, err := x.publish(ctx, site); err != nil || stopped != nil {
			return orZero(stopped), err
		}
	}
	if len(x.report.ChangedValues) > 0 {
		again, err := cloud.ReadAgain(ctx, x.cfg, state, changed)
		if err != nil {
			return x.stopped("start", cloud.Explain(err), nil, nil)
		}
		if len(again) > 0 {
			x.say(70, "%s changed, so %s starts again to read it", strings.Join(x.report.ChangedValues, ", "), strings.Join(again, ", "))
		}
	}
	x.say(75, "watching it start")
	parts, err := cloud.Watch(ctx, x.cfg, state, x.wait, func(line string) { x.say(80, "%s", line) })
	if err != nil {
		return x.stopped("start", cloud.Explain(err), nil, nil)
	}
	x.judge(parts)
	if x.report.Healthy && strings.HasPrefix(x.report.Address, "http") {
		x.say(90, "asking %s", x.report.Address)
		answer, err := cloud.Answers(ctx, x.report.Address, cloud.PatienceFor(parts, min(x.wait, 5*time.Minute)))
		if err != nil {
			// The parts run and nobody answers. What they wrote says why.
			for name, text := range cloud.LogsOf(ctx, x.cfg, state, parts, 60) {
				if x.report.Logs == nil {
					x.report.Logs = map[string]string{}
				}
				x.report.Logs[name] = x.masked(tailOf(text, maxLogTail))
			}
			x.report.Healthy = false
			x.report.Workloads = append(x.report.Workloads, WorkloadHealth{Kind: "address", Name: x.report.Address, Detail: err.Error()})
			x.report.Error = x.masked(err.Error())
		} else {
			missing := cloud.MissingFromPage(ctx, x.report.Address)
			x.report.Workloads = append(x.report.Workloads, WorkloadHealth{Kind: "address", Name: x.report.Address, Ready: missing == "", Detail: nonEmpty(missing, "answers with "+answer)})
			if missing != "" {
				x.report.Healthy, x.report.Error = false, x.masked(missing)
			}
		}
	}
	if !x.report.Healthy {
		x.report.Phase = "start"
		x.report.Error = nonEmpty(x.report.Error, "it was made, and part of it does not run")
		x.say(100, "it does not run: %s", lastLine(x.report.Error))
		return x.result("degraded")
	}
	x.say(100, "it runs%s", prefixed(": ", x.report.Address, ""))
	return x.result("applied")
}

// judge turns what AWS says about each part into whether the deployment works, with the reasons where it does not.
func (x *infrastructure) judge(parts []cloud.Part) {
	x.report.Parts, x.report.Healthy = parts, true
	for at, part := range parts {
		ready := part.Healthy != nil && *part.Healthy
		x.report.Workloads = append(x.report.Workloads, WorkloadHealth{Kind: strings.TrimPrefix(part.Type, "aws_"), Name: part.Name, Ready: ready, Detail: x.masked(strings.TrimSpace(part.State + " " + part.Detail))})
		if ready {
			continue
		}
		x.report.Healthy = false
		x.report.Error = nonEmpty(x.report.Error, x.masked(part.Name+": "+nonEmpty(part.Detail, part.State)))
		if part.Evidence != "" {
			if x.report.Logs == nil {
				x.report.Logs = map[string]string{}
			}
			x.report.Logs[part.Name] = x.masked(tailOf(part.Evidence, maxLogTail))
		}
		x.report.Parts[at].Evidence = ""
	}
}

// explainFrom adds what the parts that were made say about themselves, after an apply that stopped half way.
func (x *infrastructure) explainFrom(ctx context.Context) {
	if x.args.AWS == nil {
		return
	}
	state, err := x.runner.PullState(ctx, x.workdir)
	if err != nil {
		return
	}
	if parts, _, err := cloud.Running(ctx, x.cfg, state); err == nil {
		x.judge(parts)
		x.report.Healthy, x.report.Error = false, ""
	}
}

// publish sends a website's files to the bucket the module made for them.
func (x *infrastructure) publish(ctx context.Context, site siteUpload) (*Result, error) {
	stop := func(message, output string) (*Result, error) {
		result, err := x.stopped("website", message, strings.Split(output, "\n"), nil)
		return &result, err
	}
	bucket := x.report.Outputs[site.Bucket]
	if bucket == "" {
		return stop(fmt.Sprintf("the module has no output %q that names the website's bucket", site.Bucket), "")
	}
	directory, err := resolveModuleDirectory(x.d.root, site.Directory)
	if err != nil {
		return nil, err
	}
	if site.Dockerfile != "" {
		_, id, output, err := x.buildFor(ctx, siteImage(site))
		if err != nil {
			return nil, err
		}
		if id == "" {
			return stop("the website could not be built from "+site.Dockerfile, output)
		}
		if directory, err = os.MkdirTemp("", "forgeops-site-"); err != nil {
			return nil, err
		}
		defer func() { _ = os.RemoveAll(directory) }()
		if output := x.copyOut(ctx, id, site.Path, directory); output != "" {
			return stop("there is no "+site.Path+" in what "+site.Dockerfile+" builds", output)
		}
	}
	if _, err := cloud.PublishSite(ctx, x.cfg, directory, bucket, x.report.Outputs[site.Distribution], func(line string) { x.say(65, "%s", line) }); err != nil {
		return stop("the website could not be published: "+cloud.Explain(err), "")
	}
	return nil, nil
}

// copyOut takes a directory out of an image. It returns what Docker said when that did not work.
func (x *infrastructure) copyOut(ctx context.Context, image, from, to string) string {
	made, err := x.delivery.runner.Run(ctx, "docker", "create", image, "nothing-is-run")
	if err != nil || !made.Passed {
		return withError(made, err).Output
	}
	container := lastLine(made.Output)
	defer func() { _, _ = x.delivery.runner.Run(ctx, "docker", "rm", "-f", container) }()
	copied, err := x.delivery.runner.Run(ctx, "docker", "cp", container+":"+strings.TrimSuffix(from, "/")+"/.", to)
	if err != nil || !copied.Passed {
		return nonEmpty(withError(copied, err).Output, "it could not be copied")
	}
	return ""
}

// gone cleans up what ForgeOps itself had put beside the module, once the module's own resources are deleted.
func (x *infrastructure) gone(ctx context.Context) (Result, error) {
	x.report.Healthy = true
	if x.args.AWS != nil {
		if err := cloud.ForgetValues(ctx, x.cfg, x.valuesPath()); err != nil {
			x.say(90, "its values are still in Parameter Store: %s", cloud.Explain(err))
		}
		if others, err := x.args.AWS.OtherEnvironments(ctx, x.cfg, x.args.ProjectID, x.key); err == nil && !others {
			if removed, err := cloud.NewRegistry(x.cfg, x.who).Remove(ctx, nonEmpty(x.args.ProjectName, x.args.ProjectID)); err != nil {
				x.say(90, "its images are still in the registry: %s", cloud.Explain(err))
			} else if len(removed) > 0 {
				x.say(90, "its images were removed: %s", strings.Join(removed, ", "))
			}
		}
	}
	// The providers alone are hundreds of megabytes.
	_ = os.RemoveAll(x.data)
	x.say(100, "everything of %s was taken down", nonEmpty(x.args.EnvironmentName, "this environment"))
	return x.result("destroyed")
}

// ── what both need ───────────────────────────────────────────────────────────

// useVariables collects this project's values and names the ones the plan needs and nobody supplied. A credential may
// also be in the agent's own environment, where a developer's shell has put it.
func (x *infrastructure) useVariables() []string {
	_, missing := x.environment()
	return slices.DeleteFunc(missing, func(name string) bool { return os.Getenv(name) != "" })
}

// applicationValues are the ones the application reads. What is meant for the module itself has a name of its own.
func (x *infrastructure) applicationValues() map[string]string {
	values := map[string]string{}
	for _, name := range x.args.Environment {
		if value, known := x.values[name]; known && !strings.HasPrefix(name, "TF_VAR_") {
			values[name] = value
		}
	}
	return values
}

// configuration gives the tool the user's cloud credentials, the variables the plan names, and nothing else. What an
// application keeps in its .env is not a provider's business.
func (x *infrastructure) configuration(needed []string) iac.TofuConfig {
	config := iac.DefaultTofuConfig()
	wanted := map[string]bool{}
	for _, name := range needed {
		// In AWS the application's values travel through Parameter Store, so that they do not end up in the state.
		wanted[name] = x.args.AWS == nil || strings.HasPrefix(name, "TF_VAR_")
	}
	mayHave := func(name string) bool {
		if x.args.AWS != nil && strings.HasPrefix(name, "AWS_") {
			// The login was resolved already. A profile that is set as well would only contradict it.
			return strings.HasPrefix(name, "AWS_ENDPOINT_URL") || strings.HasPrefix(name, "AWS_USE_") || name == "AWS_CA_BUNDLE"
		}
		return wanted[name] || iac.IsCloudVariable(name)
	}
	for _, pair := range os.Environ() {
		if name, _, _ := strings.Cut(pair, "="); mayHave(name) {
			config.ExtraEnvAllow = append(config.ExtraEnvAllow, name)
		}
	}
	for name, value := range x.values {
		if mayHave(name) && value != "" {
			config.Env = append(config.Env, name+"="+value)
		}
	}
	sort.Strings(config.Env)
	return config
}

// firstError is the first thing the tool says went wrong. What comes after it is often only a consequence.
func firstError(lines []string) string {
	for _, line := range lines {
		if said, is := strings.CutPrefix(strings.TrimLeft(line, "│ "), "Error: "); is {
			return strings.TrimSpace(said)
		}
	}
	return ""
}

func (x *infrastructure) stopped(phase, message string, stdout, stderr []string) (Result, error) {
	if said := cmp.Or(firstError(stderr), firstError(stdout)); said != "" {
		message += ": " + said
	}
	x.report.Phase, x.report.Error = phase, x.masked(message)
	x.report.Output = x.masked(tailOf(strings.TrimSpace(strings.Join(append(append([]string{}, stdout...), stderr...), "\n")), maxOutputTail))
	x.sink.Progress(100, x.stage, phase+" failed: "+lastLine(x.report.Error))
	return x.result("failed")
}

func (x *infrastructure) result(status string) (Result, error) {
	x.report.ObservedAt = x.d.now().UTC().Format(time.RFC3339)
	return encoded(status, x.report)
}

func encoded(status string, report any) (Result, error) {
	body, err := json.Marshal(report)
	if err != nil {
		return Result{}, fmt.Errorf("executor: unencodable report: %w", err)
	}
	return Result{Status: status, Output: string(body)}, nil
}

func orZero(result *Result) Result {
	if result == nil {
		return Result{}
	}
	return *result
}

func stateFacts(state []byte) (serial int64, resources int) {
	var facts struct {
		Serial    int64             `json:"serial"`
		Resources []json.RawMessage `json:"resources"`
	}
	_ = json.Unmarshal(state, &facts)
	return facts.Serial, len(facts.Resources)
}

// addressAmong picks the output that says where the result can be reached. A module names it as it likes, so its value
// decides first, and its name only between hosts.
func addressAmong(outputs map[string]string) string {
	names := make([]string, 0, len(outputs))
	for name := range outputs {
		names = append(names, name)
	}
	sort.Strings(names)
	for _, name := range names {
		if value := outputs[name]; strings.HasPrefix(value, "https://") || strings.HasPrefix(value, "http://") {
			return value
		}
	}
	for _, name := range names {
		for _, word := range []string{"url", "address", "endpoint", "hostname", "dns", "ip"} {
			if strings.Contains(strings.ToLower(name), word) && !strings.ContainsAny(outputs[name], "[{ ") {
				return outputs[name]
			}
		}
	}
	return ""
}

// resolveModuleDirectory contains the module directory to the workspace root.
func resolveModuleDirectory(root, directory string) (string, error) {
	candidate := root
	if trimmed := strings.TrimSpace(directory); trimmed != "" {
		if filepath.IsAbs(trimmed) {
			candidate = trimmed
		} else {
			candidate = filepath.Join(root, trimmed)
		}
	}
	absRoot := normaliseDeepestExisting(root)
	candidate = normaliseDeepestExisting(candidate)
	relative, err := filepath.Rel(absRoot, candidate)
	if err != nil {
		return "", fmt.Errorf("%w: %q is not comparable to %q", ErrIacWorkdirOutsideRoot, candidate, absRoot)
	}
	if relative == ".." || strings.HasPrefix(relative, ".."+string(filepath.Separator)) {
		return "", fmt.Errorf("%w: %q is outside %q", ErrIacWorkdirOutsideRoot, candidate, absRoot)
	}
	return candidate, nil
}

// relativeOrSelf is a path the way the project knows it. Both ends are resolved first, because a folder can be reached
// through a link, as the temporary ones on macOS are.
func relativeOrSelf(root, path string) string {
	if relative, err := filepath.Rel(normaliseDeepestExisting(root), normaliseDeepestExisting(path)); err == nil {
		return filepath.ToSlash(relative)
	}
	return filepath.ToSlash(path)
}

// lastLines keeps the TAIL, because a tofu run's outcome is at the end.
func lastLines(lines []string, limit int) string {
	if len(lines) > limit {
		lines = lines[len(lines)-limit:]
	}
	return strings.Join(lines, "\n")
}
