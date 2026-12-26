// SPDX-License-Identifier: Apache-2.0

package executor

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"maps"
	"os/exec"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"time"

	"github.com/parag8487/ForgeOps/agent/internal/validator"
)

func (x *delivery) kubeArgs(args ...string) []string {
	var base []string
	if x.args.Context != "" {
		base = append(base, "--context", x.args.Context)
	}
	if x.args.Namespace != "" {
		base = append(base, "--namespace", x.args.Namespace)
	}
	return append(base, args...)
}

// useCluster settles which cluster this goes to, and says so: "whatever was current" is not an answer to that later. Then
// it makes sure that the cluster answers, before minutes are spent on building something for it. `stop` means it did not.
func (x *delivery) useCluster(ctx context.Context) (result Result, stop bool, err error) {
	if _, lookErr := x.runner.Look("kubectl"); lookErr != nil {
		return Result{}, true, fmt.Errorf("%w: %w", ErrKubectlMissing, lookErr)
	}
	x.report.KubectlVersion = x.runner.Version(ctx, "kubectl", "version", "--client=true", "-o", "yaml")
	if x.args.Context == "" {
		if outcome, runErr := x.runner.Run(ctx, "kubectl", "config", "current-context"); runErr == nil && outcome.Passed {
			x.args.Context = strings.TrimSpace(outcome.Output)
		}
	}
	x.report.ClusterContext = nonEmpty(x.args.Context, "unknown (kubectl reported no current context)")
	if answer, runErr := x.runner.Run(ctx, "kubectl", x.kubeArgs("get", "--raw=/version", "--request-timeout=20s")...); runErr != nil || !answer.Passed {
		message := "the cluster " + x.args.Context + " does not answer. Start it, or choose another one, and deploy again."
		if x.args.Context == "" {
			message = "kubectl on this computer is not set up for any cluster. Set it up for yours, and deploy again."
		}
		result, err = x.failed("cluster", message, withError(answer, runErr))
		return result, true, err
	}
	return Result{}, false, nil
}

// kubernetes applies the approved manifests in order and waits for what they start.
func (x *delivery) kubernetes(ctx context.Context, files []string) (Result, error) {
	if result, stop, err := x.useCluster(ctx); stop {
		return result, err
	}
	targets := manifestTargets(files)
	if x.spec.Destroy {
		return x.takeDownManifests(ctx, targets)
	}
	changed, stop, result, err := x.clusterSecret(ctx)
	if stop {
		return result, err
	}
	if result, stop, err = x.buildClusterImages(ctx); stop {
		return result, err
	}
	x.say(20, "applying %d manifest(s) to %s", len(targets), x.report.ClusterContext)
	for index, target := range targets {
		outcome, err := x.runner.Run(ctx, "kubectl", x.kubeArgs("apply", target.flag, target.path)...)
		if err != nil || !outcome.Passed {
			return x.failed("apply", fmt.Sprintf("kubectl refused %s (%d of %d; already applied: %s)",
				x.shown(target.path), index+1, len(targets), nonEmpty(strings.Join(x.report.Applied, ", "), "nothing")), withError(outcome, err))
		}
		for _, line := range strings.Split(outcome.Output, "\n") {
			if line = strings.TrimSpace(line); line != "" {
				x.report.Applied = append(x.report.Applied, line)
			}
		}
	}
	x.restartWhatRunsOld(ctx, changed)
	x.awaitRollouts(ctx)
	return x.finishedCluster()
}

// ── the values a cluster step needs ──────────────────────────────────────────────

const (
	madeBy = "forgeops"
	// secretFacts prints who made a Secret, the digest of its values, and the names in it. Never a value.
	secretFacts = `{{with .metadata.labels}}{{index . "app.kubernetes.io/managed-by"}}{{end}}|` +
		`{{with .metadata.annotations}}{{index . "forgeops.dev/values"}}{{end}}|{{range $name, $_ := .data}}{{$name}} {{end}}`
)

// clusterSecret puts the values the plan names into the Secret its manifests read, before anything that reads it. One
// that ForgeOps did not make is never touched: it may hold the production values, and what is here may not be those.
// `changed` means that the values differ from what the running workloads started with.
func (x *delivery) clusterSecret(ctx context.Context) (changed, stop bool, result Result, err error) {
	if len(x.spec.Environment) == 0 {
		return false, false, Result{}, nil
	}
	fail := func(phase, message string, outcome validator.Outcome) (bool, bool, Result, error) {
		result, err := x.failed(phase, message, outcome)
		return false, true, result, err
	}
	_, missing := x.environment()
	name := x.spec.Secret
	if name == "" {
		if len(missing) > 0 {
			return fail("configuration", missingVariables(missing), validator.Outcome{})
		}
		return false, false, Result{}, nil
	}
	found, runErr := x.runner.Run(ctx, "kubectl", x.kubeArgs("get", "secret", name, "-o", "go-template="+secretFacts)...)
	exists := runErr == nil && found.Passed
	if !exists && !strings.Contains(found.Output, "NotFound") {
		return fail("secret", "the cluster did not say whether the Secret "+name+" exists", withError(found, runErr))
	}
	owner, facts, _ := strings.Cut(found.Output, "|")
	digest, names, _ := strings.Cut(facts, "|")
	if exists && owner != madeBy {
		x.say(12, "the Secret %s is in the cluster already and ForgeOps did not make it, so it is used as it is", name)
		return false, false, Result{}, nil
	}
	held := strings.Fields(names)
	nowhere := slices.DeleteFunc(slices.Clone(missing), func(one string) bool { return exists && slices.Contains(held, one) })
	if len(nowhere) > 0 {
		return fail("configuration", missingVariables(nowhere), validator.Outcome{})
	}
	if len(missing) > 0 {
		x.say(12, "this computer has no value for %s, so the Secret %s stays as it was", strings.Join(missing, ", "), name)
		return false, false, Result{}, nil
	}
	values := map[string]string{}
	for _, variable := range x.spec.Environment {
		values[variable] = x.values[variable]
	}
	if exists && digest == valuesDigest(values) {
		return false, false, Result{}, nil
	}
	if namespace := x.args.Namespace; namespace != "" {
		if there, _ := x.runner.Run(ctx, "kubectl", x.kubeArgs("get", "namespace", namespace)...); !there.Passed {
			if outcome, applyErr := x.applyObject(ctx, map[string]any{"apiVersion": "v1", "kind": "Namespace", "metadata": map[string]any{"name": namespace}}); applyErr != nil || !outcome.Passed {
				return fail("secret", "the namespace "+namespace+" could not be created", withError(outcome, applyErr))
			}
		}
	}
	metadata := map[string]any{
		"name": name, "labels": map[string]string{"app.kubernetes.io/managed-by": madeBy},
		"annotations": map[string]string{"forgeops.dev/values": valuesDigest(values)},
	}
	if x.args.Namespace != "" {
		metadata["namespace"] = x.args.Namespace
	}
	x.say(14, "writing %s to the Secret %s", strings.Join(slices.Sorted(maps.Keys(values)), ", "), name)
	outcome, applyErr := x.applyObject(ctx, map[string]any{"apiVersion": "v1", "kind": "Secret", "type": "Opaque", "metadata": metadata, "stringData": values})
	if applyErr != nil || !outcome.Passed {
		return fail("secret", "the Secret "+name+" could not be written", withError(outcome, applyErr))
	}
	return exists, false, Result{}, nil
}

// applyObject hands an object to the cluster through kubectl's input. Server-side, because the ordinary apply keeps a
// readable copy of everything in an annotation.
func (x *delivery) applyObject(ctx context.Context, object map[string]any) (validator.Outcome, error) {
	body, err := json.Marshal(object)
	if err != nil {
		return validator.Outcome{}, err
	}
	return x.runner.RunWithStdin(ctx, string(body), "kubectl", x.kubeArgs("apply", "--server-side", "--force-conflicts", "--field-manager", madeBy, "-f", "-")...)
}

func valuesDigest(values map[string]string) string {
	sum := sha256.New()
	for _, name := range slices.Sorted(maps.Keys(values)) {
		_, _ = fmt.Fprintf(sum, "%s=%s\x00", name, values[name])
	}
	return hex.EncodeToString(sum.Sum(nil))
}

// awaitRollouts waits for every workload among what was applied, and explains the ones that did not come up.
func (x *delivery) awaitRollouts(ctx context.Context) {
	x.say(60, "waiting for the workloads, up to %s each", x.wait)
	for _, line := range x.report.Applied {
		kind, name := parseAppliedResource(line)
		if _, waitable := workloadKinds[kind]; !waitable || name == "" {
			continue
		}
		started := time.Now()
		outcome, err := x.runner.Run(ctx, "kubectl", x.kubeArgs("rollout", "status", kind+"/"+name, "--timeout", x.wait.String())...)
		health := WorkloadHealth{
			Kind: kind, Name: name, Ready: err == nil && outcome.Passed, WaitedSeconds: int(time.Since(started).Seconds()),
			// kubectl's own words: "1 of 3 updated replicas are available" says where to look.
			Detail: nonEmpty(lastLine(outcome.Output), "kubectl reported no reason"),
		}
		if !health.Ready {
			x.explainWorkload(ctx, kind, name)
		}
		x.report.Workloads = append(x.report.Workloads, health)
	}
}

// explainWorkload keeps what an engineer would look at next: the pods, their events, and the log of the last crash.
func (x *delivery) explainWorkload(ctx context.Context, kind, name string) {
	selector, _ := x.runner.Run(ctx, "kubectl", x.kubeArgs("get", kind+"/"+name, "-o", "jsonpath={.spec.selector.matchLabels}")...)
	labels := labelSelector(selector.Output)
	var parts []string
	if labels != "" {
		described, _ := x.runner.Run(ctx, "kubectl", x.kubeArgs("describe", "pods", "-l", labels)...)
		parts = append(parts, tailOf(described.Output, maxLogTail/2))
		log, _ := x.runner.Run(ctx, "kubectl", x.kubeArgs("logs", "-l", labels, "--all-containers", "--tail", "80")...)
		parts = append(parts, log.Output)
		if crashed, err := x.runner.Run(ctx, "kubectl", x.kubeArgs("logs", "-l", labels, "--all-containers", "--previous", "--tail", "80")...); err == nil && crashed.Passed {
			parts = append(parts, "Before the last restart:\n"+crashed.Output)
		}
	}
	x.keepLog(kind+"/"+name, strings.Join(parts, "\n\n"))
}

var labelPair = regexp.MustCompile(`"([^"]+)":"([^"]*)"`)

func labelSelector(document string) string {
	var pairs []string
	for _, match := range labelPair.FindAllStringSubmatch(document, -1) {
		pairs = append(pairs, match[1]+"="+match[2])
	}
	return strings.Join(pairs, ",")
}

// finishedCluster differs from finished in one way: a set of manifests with nothing to wait for, such as a Service and a
// ConfigMap, is a complete deployment.
func (x *delivery) finishedCluster() (Result, error) {
	if len(x.report.Workloads) == 0 {
		x.report.Healthy = true
		x.say(100, "%d resource(s) applied, none of them a workload to wait for", len(x.report.Applied))
		return x.result("applied")
	}
	return x.finished()
}

// helm installs or upgrades the approved chart. Helm itself waits, and puts the previous release back when it fails.
func (x *delivery) helm(ctx context.Context, files []string) (Result, error) {
	if _, err := x.runner.Look("helm"); err != nil {
		return x.failed("helm", "Helm is not installed on this computer. Install it and deploy again.", validator.Outcome{Output: err.Error()})
	}
	if result, stop, err := x.useCluster(ctx); stop {
		return result, err
	}
	release := nonEmpty(x.spec.Release, x.workspaceName())
	if x.spec.Destroy {
		arguments := []string{"uninstall", release, "--ignore-not-found", "--wait", "--timeout", x.wait.String()}
		if x.args.Context != "" {
			arguments = append(arguments, "--kube-context", x.args.Context)
		}
		if x.args.Namespace != "" {
			arguments = append(arguments, "--namespace", x.args.Namespace)
		}
		if gone, err := x.run(ctx, 60, "helm", arguments...); err != nil || !gone.Passed {
			return x.failed("take down", "the release "+release+" could not be uninstalled", withError(gone, err))
		}
		return x.takenDown(ctx, "the release "+release, "")
	}
	chart, err := resolveModuleDirectory(x.d.root, x.spec.Directory)
	if err != nil {
		return Result{}, err
	}
	changed, stop, result, err := x.clusterSecret(ctx)
	if stop {
		return result, err
	}
	if result, stop, err = x.buildClusterImages(ctx); stop {
		return result, err
	}
	args := []string{"upgrade", "--install", release, chart, "--atomic", "--wait", "--timeout", x.wait.String(), "--create-namespace"}
	if x.args.Context != "" {
		args = append(args, "--kube-context", x.args.Context)
	}
	if x.args.Namespace != "" {
		args = append(args, "--namespace", x.args.Namespace)
	}
	for _, file := range files {
		// The chart's own values.yaml is read by Helm; only values kept elsewhere have to be named.
		if base := strings.ToLower(filepath.Base(file)); strings.HasPrefix(base, "values") && file != filepath.Join(chart, "values.yaml") {
			args = append(args, "-f", file)
		}
	}
	x.say(40, "installing the release %s on %s", release, x.report.ClusterContext)
	outcome, runErr := x.run(ctx, 60, "helm", args...)
	if runErr != nil || !outcome.Passed {
		return x.failed("helm", "the release could not be installed, and Helm put the previous one back", withError(outcome, runErr))
	}
	if changed || len(x.rebuilt) > 0 {
		// Helm notices neither a changed Secret nor a new image under an old name, so what it left alone runs as before.
		restarted, restartErr := x.runner.Run(ctx, "kubectl", x.kubeArgs("rollout", "restart", "deployment,statefulset,daemonset", "-l", "app.kubernetes.io/instance="+release)...)
		if restartErr != nil || !restarted.Passed {
			x.say(95, "the values or an image changed. Restart the workloads of %s, so that they use them", release)
		}
	}
	x.report.Applied = append(x.report.Applied, "release/"+release)
	x.report.Workloads = append(x.report.Workloads, WorkloadHealth{Kind: "release", Name: release, Ready: true, Detail: "installed, and its workloads are ready"})
	return x.finished()
}

// ── images a cluster step needs ──────────────────────────────────────────────────

// buildClusterImages builds the images the manifests name and puts them where the cluster can get them. `stop` means the
// step has ended here.
func (x *delivery) buildClusterImages(ctx context.Context) (result Result, stop bool, err error) {
	if len(x.spec.Images) == 0 {
		return Result{}, false, nil
	}
	if down := x.needDocker(ctx); down != nil {
		result, err = x.failed("docker", "Docker is not running on this computer, and the images have to be built with it.", *down)
		return result, true, err
	}
	if full := x.noRoom(); full != "" {
		result, err = x.failed("docker", full, validator.Outcome{})
		return result, true, err
	}
	for _, image := range x.spec.Images {
		dockerfile, _, resolveErr := x.d.resolveTarget(image.Dockerfile)
		if resolveErr != nil {
			return Result{}, true, resolveErr
		}
		before := x.imageID(ctx, image.Name)
		went, result, stop, err := x.goBack(ctx, image.Name, image.Name)
		if stop {
			return result, true, err
		}
		if !went {
			var more []string
			if image.Platform != "" {
				more = []string{"--platform", image.Platform}
			}
			if outcome, buildErr := x.build(ctx, dockerfile, image.Context, image.Name, more...); buildErr != nil || !outcome.Passed {
				result, err = x.failed("image build", "the image "+image.Name+" could not be built from "+image.Dockerfile, withError(outcome, buildErr))
				return result, true, err
			}
			x.keep(ctx, image.Name, image.Name)
		}
		if x.imageID(ctx, image.Name) != before {
			if x.rebuilt == nil {
				x.rebuilt = map[string]bool{}
			}
			x.rebuilt[image.Name] = true
		}
		x.say(58, "making %s available to %s", image.Name, x.report.ClusterContext)
		if outcome, offerErr := x.offerImage(ctx, image.Name); offerErr != nil || !outcome.Passed {
			result, err = x.failed("image delivery", "the cluster could not be given the image "+image.Name, withError(outcome, offerErr))
			return result, true, err
		}
	}
	return Result{}, false, nil
}

// offerImage puts a local image where the cluster can get it: straight into a cluster that runs on this computer,
// through a registry for every other one.
func (x *delivery) offerImage(ctx context.Context, image string) (validator.Outcome, error) {
	cluster := x.report.ClusterContext
	switch {
	case strings.HasPrefix(cluster, "kind-"):
		return x.loadIntoKind(ctx, strings.TrimPrefix(cluster, "kind-"), image)
	case cluster == "minikube":
		return x.run(ctx, 59, "minikube", "image", "load", image)
	case cluster == "docker-desktop" || cluster == "rancher-desktop" || cluster == "orbstack":
		return validator.Outcome{Passed: true}, nil // the cluster and Docker share one image store
	case strings.HasPrefix(cluster, "k3d-"):
		return x.run(ctx, 59, "k3d", "image", "import", image, "-c", strings.TrimPrefix(cluster, "k3d-"))
	default:
		if !namesRegistry(image) {
			return validator.Outcome{Output: fmt.Sprintf("The cluster %[1]s does not run on this computer, so it gets its images from a registry, "+
				"and the name %[2]s does not say from which one. Nothing was sent anywhere. Name it like registry.example.com/team/%[2]s, or "+
				"docker.io/you/%[2]s for Docker Hub, both in the manifests and in the delivery.", cluster, image)}, nil
		}
		return x.pushSignedIn(ctx, image)
	}
}

// namesRegistry reports whether an image's name says where it is kept. Docker takes what is before the first slash for a
// registry only when it looks like a host, and sends everything else to Docker Hub.
func namesRegistry(image string) bool {
	host, _, found := strings.Cut(image, "/")
	return found && (host == "localhost" || strings.ContainsAny(host, ".:"))
}

// loadIntoKind streams the image into every node, which needs nothing installed besides Docker.
func (x *delivery) loadIntoKind(ctx context.Context, cluster, image string) (validator.Outcome, error) {
	nodes, err := x.runner.Run(ctx, "docker", "ps", "--filter", "label=io.x-k8s.kind.cluster="+cluster, "--format", "{{.Names}}")
	if err != nil || !nodes.Passed || strings.TrimSpace(nodes.Output) == "" {
		return withError(validator.Outcome{Command: nodes.Command, Output: "no running node of the kind cluster " + cluster + " was found\n" + nodes.Output}, err), nil
	}
	for _, node := range strings.Fields(nodes.Output) {
		save := exec.CommandContext(ctx, "docker", "save", image)
		load := exec.CommandContext(ctx, "docker", "exec", "-i", node, "ctr", "--namespace=k8s.io", "images", "import", "--all-platforms", "--digests", "--snapshotter=overlayfs", "-")
		reader, writer := io.Pipe()
		save.Stdout, load.Stdin = writer, reader
		var said strings.Builder
		load.Stdout, load.Stderr = &said, &said
		if startErr := load.Start(); startErr != nil {
			return validator.Outcome{Output: startErr.Error()}, nil
		}
		saveErr := save.Run()
		_ = writer.CloseWithError(saveErr)
		if loadErr := load.Wait(); loadErr != nil || saveErr != nil {
			return validator.Outcome{Command: load.Args, Output: strings.TrimSpace(said.String() + "\n" + errorText(saveErr) + " " + errorText(loadErr))}, nil
		}
	}
	return validator.Outcome{Passed: true}, nil
}

func errorText(err error) string {
	if err == nil {
		return ""
	}
	return err.Error()
}
