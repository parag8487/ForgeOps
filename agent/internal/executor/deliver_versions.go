// SPDX-License-Identifier: Apache-2.0

package executor

// Keeping what a deployment ran, going back to it, and taking a deployment down.
//
// GOING BACK IS NOT DEPLOYING AGAIN. The files and the code on this computer are today's, so building them once more gives
// today's version under an old name. What an earlier deployment ran are its images, so those are kept for a while, each
// under a name of its own, and going back starts them again without building anything.

import (
	"context"
	"encoding/json"
	"fmt"
	"maps"
	"regexp"
	"slices"
	"strings"

	"github.com/parag8487/ForgeOps/agent/internal/cloud"
	"github.com/parag8487/ForgeOps/agent/internal/validator"
)

// keptVersions is how many deployments of each image can be gone back to.
const keptVersions = 5

var notInARepository = regexp.MustCompile(`[^a-z0-9]+`)

// keep gives an image that was just built a second name, which no later build takes away from it.
func (x *delivery) keep(ctx context.Context, name, image string) {
	repository := x.keptRepository(name)
	kept := repository + ":" + shortID(x.args.DeploymentID)
	if tagged, err := x.runner.Run(ctx, "docker", "tag", image, kept); err == nil && tagged.Passed {
		x.note(name, kept)
		x.removeOldImages(ctx, repository)
	}
}

func (x *delivery) keptRepository(name string) string {
	return "forgeops/kept-" + strings.Trim(notInARepository.ReplaceAllString(strings.ToLower(x.workspaceName()+"-"+name), "-"), "-")
}

func (x *delivery) note(name, image string) {
	if x.report.Images == nil {
		x.report.Images = map[string]string{}
	}
	x.report.Images[name] = image
}

// goBack puts the kept version of an image where the files expect it. `stop` means it is not there any more.
func (x *delivery) goBack(ctx context.Context, name, image string) (went bool, result Result, stop bool, err error) {
	kept := x.spec.Versions[name]
	if kept == "" {
		return false, Result{}, false, nil
	}
	if tagged, runErr := x.runner.Run(ctx, "docker", "tag", kept, image); runErr != nil || !tagged.Passed {
		result, err = x.failed("image", fmt.Sprintf("The version of %s to go back to is not on this computer any more. The last %d are kept, and none once it was taken down.", name, keptVersions), withError(tagged, runErr))
		return false, result, true, err
	}
	x.say(50, "going back to %s", kept)
	x.note(name, kept)
	return true, Result{}, false, nil
}

func (x *delivery) imageID(ctx context.Context, image string) string {
	outcome, err := x.runner.Run(ctx, "docker", "image", "inspect", "--format", "{{.Id}}", image)
	if err != nil || !outcome.Passed {
		return ""
	}
	return strings.TrimSpace(outcome.Output)
}

// restartWhatRunsOld restarts the workloads whose manifests are the same as before, when what they run is not: another
// value, or an image that was built again under its old name. The cluster notices neither by itself, and the old version
// would go on running under the word "deployed".
func (x *delivery) restartWhatRunsOld(ctx context.Context, valuesChanged bool) {
	if !valuesChanged && len(x.rebuilt) == 0 {
		return
	}
	for _, line := range x.report.Applied {
		kind, name := parseAppliedResource(line)
		if _, workload := workloadKinds[kind]; !workload || name == "" || !strings.HasSuffix(line, "unchanged") {
			continue
		}
		why := "the changed values"
		if !valuesChanged {
			images, _ := x.runner.Run(ctx, "kubectl", x.kubeArgs("get", kind+"/"+name, "-o", "jsonpath={.spec.template.spec['initContainers','containers'][*].image}")...)
			if !slices.ContainsFunc(strings.Fields(images.Output), func(image string) bool { return x.rebuilt[image] }) {
				continue
			}
			why = "the new version of its image"
		}
		x.say(55, "restarting %s, so that it runs with %s", name, why)
		_, _ = x.runner.Run(ctx, "kubectl", x.kubeArgs("rollout", "restart", kind+"/"+name)...)
	}
}

// ── taking down ──────────────────────────────────────────────────────────────

func (x *delivery) takenDown(ctx context.Context, what, kept string) (Result, error) {
	x.report.Destroys, x.report.Healthy = true, true
	x.say(100, "%s was taken down%s", what, prefixed(". ", kept, ""))
	return x.result("destroyed")
}

func (x *delivery) takeDownContainer(ctx context.Context, name string) (Result, error) {
	x.remove(ctx, name)
	x.remove(ctx, name+"-previous")
	if left, err := x.runner.Run(ctx, "docker", "container", "inspect", name); err == nil && left.Passed {
		return x.failed("take down", "the container "+name+" could not be removed", left)
	}
	x.removeImages(ctx, "forgeops/"+name)
	return x.takenDown(ctx, name, x.volumesOf(name+"-"))
}

// removeImages removes every version of an image that was built here. One that something else still runs stays, because
// Docker refuses to remove it.
func (x *delivery) removeImages(ctx context.Context, repository string) {
	outcome, err := x.runner.Run(ctx, "docker", "image", "ls", repository, "--format", "{{.Tag}}")
	if err != nil || !outcome.Passed {
		return
	}
	for _, tag := range strings.Fields(outcome.Output) {
		_, _ = x.runner.Run(ctx, "docker", "image", "rm", repository+":"+tag)
	}
}

// volumesOf says what is still stored, because nobody should have to wonder where the data went.
func (x *delivery) volumesOf(prefix string) string {
	outcome, err := x.runner.Run(context.Background(), "docker", "volume", "ls", "--format", "{{.Name}}", "--filter", "name=^"+prefix)
	names := strings.Fields(outcome.Output)
	if err != nil || !outcome.Passed || len(names) == 0 {
		return ""
	}
	return "What it stored is still there, in the volume " + strings.Join(names, ", ")
}

// keptKinds hold what a deployment has stored, or more than this deployment.
var keptKinds = map[string]bool{"PersistentVolumeClaim": true, "PersistentVolume": true, "Namespace": true, "StorageClass": true, "CustomResourceDefinition": true}

func (x *delivery) takeDownManifests(ctx context.Context, targets []manifestTarget) (Result, error) {
	var stored []string
	for _, target := range slices.Backward(targets) {
		found, err := x.runner.Run(ctx, "kubectl", x.kubeArgs("get", target.flag, target.path, "--ignore-not-found", "-o", "json")...)
		if err != nil || !found.Passed {
			return x.failed("take down", "the cluster did not say what is there of "+x.shown(target.path), withError(found, err))
		}
		for _, one := range objectsIn(found.Output) {
			if keptKinds[one.Kind] {
				if one.Kind == "PersistentVolumeClaim" {
					stored = append(stored, one.Metadata.Name)
				}
				continue
			}
			arguments := []string{"delete", strings.ToLower(one.Kind) + "/" + one.Metadata.Name, "--ignore-not-found"}
			if one.Metadata.Namespace != "" {
				arguments = append(arguments, "--namespace", one.Metadata.Namespace)
			}
			if x.args.Context != "" {
				arguments = append(arguments, "--context", x.args.Context)
			}
			gone, err := x.run(ctx, 60, "kubectl", arguments...)
			if err != nil || !gone.Passed {
				return x.failed("take down", one.Kind+" "+one.Metadata.Name+" could not be deleted", withError(gone, err))
			}
			x.report.Applied = append(x.report.Applied, lastLine(gone.Output))
		}
	}
	kept := ""
	if len(stored) > 0 {
		kept = "What it stored is still there, in the claim " + strings.Join(stored, ", ")
	}
	return x.takenDown(ctx, "everything of it on "+x.report.ClusterContext, kept)
}

type clusterObject struct {
	Kind     string `json:"kind"`
	Metadata struct {
		Name      string `json:"name"`
		Namespace string `json:"namespace"`
	} `json:"metadata"`
}

// objectsIn reads what `kubectl get -o json` prints: nothing, one object, or a list of them.
func objectsIn(output string) []clusterObject {
	var list struct {
		clusterObject
		Items []clusterObject `json:"items"`
	}
	if json.Unmarshal([]byte(strings.TrimSpace(output)), &list) != nil || list.Kind == "" {
		return nil
	}
	if strings.HasSuffix(list.Kind, "List") {
		return list.Items
	}
	return []clusterObject{list.clusterObject}
}

// ── the user's registry in AWS ───────────────────────────────────────────────

var inECR = regexp.MustCompile(`^\d{12}\.dkr\.ecr\.([a-z0-9-]+)\.amazonaws\.com(\.cn)?/`)

// pushSignedIn sends an image to its registry. One in AWS is made and signed in to first, with the environment's account.
func (x *delivery) pushSignedIn(ctx context.Context, image string) (validator.Outcome, error) {
	where := inECR.FindStringSubmatch(image)
	if where == nil || x.args.AWS == nil {
		return x.run(ctx, 59, "docker", "push", image)
	}
	login := *x.args.AWS
	login.Region = where[1]
	cfg, who, err := login.Open(ctx)
	if err != nil {
		return validator.Outcome{Output: cloud.Explain(err)}, nil
	}
	registry := cloud.NewRegistry(cfg, who)
	if _, err := registry.Prepare(ctx, image, map[string]string{cloud.ProjectTag: x.args.ProjectID}); err != nil {
		return validator.Outcome{Output: cloud.Explain(err)}, nil
	}
	user, password, err := registry.Password(ctx)
	if err != nil {
		return validator.Outcome{Output: cloud.Explain(err)}, nil
	}
	home, forget, err := dockerSignedIn(registry.Host, user, password)
	defer forget()
	if err != nil {
		return validator.Outcome{}, err
	}
	return x.run(ctx, 59, "docker", "--config", home, "push", image)
}

// builtServices are the services of a stack that are built here, with the name Compose gives the image of each.
func builtServices(project string, model composeModel) map[string]string {
	images := map[string]string{}
	for _, name := range slices.Sorted(maps.Keys(model.Services)) {
		if service := model.Services[name]; service.Build != nil {
			images[name] = nonEmpty(service.Image, project+"-"+name)
		}
	}
	return images
}
