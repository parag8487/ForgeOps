// SPDX-License-Identifier: Apache-2.0

package executor

import (
	"context"
	"encoding/json"
	"fmt"
	"path"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"time"

	"github.com/parag8487/ForgeOps/agent/internal/validator"
)

// inspectedContainer is the part of `docker inspect` that says whether a container works.
type inspectedContainer struct {
	State struct {
		Status   string `json:"Status"`
		ExitCode int    `json:"ExitCode"`
		Error    string `json:"Error"`
		Health   *struct {
			Status string `json:"Status"`
			Log    []struct {
				ExitCode int    `json:"ExitCode"`
				Output   string `json:"Output"`
			} `json:"Log"`
		} `json:"Health"`
	} `json:"State"`
	RestartCount int `json:"RestartCount"`
}

// docker builds one image from the approved file and runs one container from it. The container it replaces is kept until
// the new one is healthy, and started again when it is not.
func (x *delivery) docker(ctx context.Context, dockerfile string) (Result, error) {
	if down := x.needDocker(ctx); down != nil {
		return x.failed("docker", "Docker is not running on this computer. Start it and deploy again.", *down)
	}
	if full := x.noRoom(); full != "" {
		return x.failed("docker", full, validator.Outcome{})
	}
	name := x.containerName(x.shown(dockerfile))
	if x.spec.Destroy {
		return x.takeDownContainer(ctx, name)
	}
	if _, missing := x.environment(); len(missing) > 0 {
		return x.failed("configuration", missingVariables(missing), validator.Outcome{})
	}
	kept, err := x.volumes(name)
	if err != nil {
		return x.failed("configuration", err.Error(), validator.Outcome{})
	}
	image := fmt.Sprintf("forgeops/%s:%s", name, shortID(x.args.DeploymentID))
	went, result, stop, err := x.goBack(ctx, "image", image)
	if stop {
		return result, err
	}
	var outcome validator.Outcome
	if !went {
		if outcome, err = x.build(ctx, dockerfile, x.spec.Context, image); err != nil || !outcome.Passed {
			return x.failed("image build", "the image could not be built from "+x.shown(dockerfile), withError(outcome, err))
		}
	}
	x.note("image", image)

	containerPort := x.spec.ContainerPort
	if containerPort == 0 {
		containerPort = x.exposedPort(ctx, image)
	}
	run := []string{"run", "-d", "--name", name, "--restart", "unless-stopped", "--label", "forgeops.workspace=" + x.workspaceName(),
		"--label", "forgeops.deployment=" + x.args.DeploymentID}
	variables, env := x.dockerVariables()
	run = append(append(run, variables...), kept...)

	previous := name + "-previous"
	replaced := x.setAside(ctx, name, previous)
	hostPort := 0
	if containerPort > 0 {
		wanted := x.spec.HostPort
		if wanted == 0 {
			wanted = containerPort
		}
		hostPort = freePort(wanted)
		if hostPort != wanted {
			x.say(74, "port %d on this computer is taken by something else, so it is published on %d", wanted, hostPort)
		}
		run = append(run, "-p", fmt.Sprintf("%d:%d", hostPort, containerPort))
		x.report.Address = fmt.Sprintf("http://localhost:%d", hostPort)
	}
	x.say(75, "starting %s", name)
	outcome, err = (&validator.Runner{Dir: x.runner.Dir, Env: env}).Run(ctx, "docker", append(run, image)...)
	if err != nil || !outcome.Passed {
		x.remove(ctx, name)
		x.putBack(ctx, replaced, previous, name, hostPort)
		return x.failed("container start", "the container could not be started", withError(outcome, err))
	}

	health := x.awaitContainer(ctx, name, hostPort, x.wait)
	x.report.Applied = append(x.report.Applied, "container/"+name, "image/"+image)
	x.report.Workloads = append(x.report.Workloads, health)
	if health.Ready {
		if replaced {
			x.remove(ctx, previous)
		}
		x.removeOldImages(ctx, "forgeops/"+name)
		return x.finished()
	}
	x.keepLog(name, x.containerLog(ctx, name))
	x.remove(ctx, name)
	if x.putBack(ctx, replaced, previous, name, hostPort) {
		x.report.Error = "the new version did not become healthy, so the previous one is running again: " + health.Detail
	}
	x.report.Address = ""
	return x.finished()
}

// build runs `docker build` on the file as it is. Only a network fault is tried again: any other failure is the same the
// second time.
func (x *delivery) build(ctx context.Context, dockerfile, buildContext, image string, more ...string) (validator.Outcome, error) {
	directory, err := resolveModuleDirectory(x.d.root, buildContext)
	if err != nil {
		return validator.Outcome{Output: err.Error()}, nil
	}
	x.pullBaseImages(ctx, parseDockerfileImages(dockerfile))
	var outcome validator.Outcome
	for attempt := 1; attempt <= 3; attempt++ {
		x.say(50, "building %s from %s", image, filepath.ToSlash(relativeOrSelf(x.d.root, dockerfile)))
		arguments := append([]string{"build", "--progress=plain", "-t", image, "-f", dockerfile}, more...)
		outcome, err = x.run(ctx, 55, "docker", append(arguments, directory)...)
		if err != nil || outcome.Passed || ClassifyError("build", outcome.ExitCode, outcome.Output, "").Class != ErrorClassTransient {
			break
		}
		x.say(50, "the network failed during the build; trying again")
		select {
		case <-ctx.Done():
			return outcome, ctx.Err()
		case <-time.After(time.Duration(attempt*4) * time.Second):
		}
	}
	return outcome, err
}

// volumes are the flags that keep what has to outlive a container, each directory in a volume named after it. A new
// version of the application finds there what the last one left.
func (x *delivery) volumes(container string) (flags []string, err error) {
	for _, directory := range x.spec.Volumes {
		clean := path.Clean(directory)
		if !path.IsAbs(clean) || clean == "/" || strings.ContainsAny(directory, ":,") {
			return nil, fmt.Errorf("%q is not a directory in the container that can be kept", directory)
		}
		volume := container + "-" + sanitizeComposeProject(strings.Trim(strings.ReplaceAll(clean, "/", "-"), "-"))
		x.say(72, "what is in %s is kept in the volume %s", clean, volume)
		flags = append(flags, "-v", volume+":"+clean)
	}
	return flags, nil
}

// containerName is stable between deployments of the same file, which is what lets the new one replace the old.
func (x *delivery) containerName(dockerfile string) string {
	name := x.workspaceName()
	directory, base := path.Split(filepath.ToSlash(dockerfile))
	part := strings.Trim(directory, "/")
	if strings.ToLower(base) != "dockerfile" {
		part += "-" + regexp.MustCompile(`(?i)\.?dockerfile\.?`).ReplaceAllString(base, "")
	}
	if part = sanitizeComposeProject(strings.Trim(strings.NewReplacer("/", "-", ".", "-").Replace(part), "-")); part != "" && part != "project" {
		name += "-" + part
	}
	return name
}

func shortID(id string) string {
	id = strings.ReplaceAll(id, "-", "")
	if len(id) > 12 {
		id = id[:12]
	}
	return nonEmpty(id, "latest")
}

func (x *delivery) exposedPort(ctx context.Context, image string) int {
	outcome, err := x.runner.Run(ctx, "docker", "image", "inspect", "--format", "{{json .Config.ExposedPorts}}", image)
	if err != nil || !outcome.Passed {
		return 0
	}
	var ports map[string]any
	if json.Unmarshal([]byte(outcome.Output), &ports) != nil {
		return 0
	}
	lowest := 0
	for entry := range ports {
		number, protocol, _ := strings.Cut(entry, "/")
		if port, convErr := strconv.Atoi(number); convErr == nil && protocol != "udp" && (lowest == 0 || port < lowest) {
			lowest = port
		}
	}
	return lowest
}

// setAside stops the running container and keeps it under another name. Reports whether there was one.
func (x *delivery) setAside(ctx context.Context, name, previous string) bool {
	if outcome, err := x.runner.Run(ctx, "docker", "container", "inspect", "--format", "{{.State.Running}}", name); err != nil || !outcome.Passed {
		return false
	}
	x.remove(ctx, previous)
	_, _ = x.runner.Run(ctx, "docker", "stop", "--time", "10", name)
	outcome, err := x.runner.Run(ctx, "docker", "rename", name, previous)
	return err == nil && outcome.Passed
}

// putBack starts the container that was set aside, and reports whether it works again. "Running again" is said to a
// user whose new version just failed, so it is checked and not assumed.
func (x *delivery) putBack(ctx context.Context, replaced bool, previous, name string, hostPort int) bool {
	if !replaced {
		return false
	}
	_, _ = x.runner.Run(ctx, "docker", "rename", previous, name)
	if outcome, err := x.runner.Run(ctx, "docker", "start", name); err != nil || !outcome.Passed {
		return false
	}
	return x.awaitContainer(ctx, name, hostPort, 45*time.Second).Ready
}

func (x *delivery) remove(ctx context.Context, name string) {
	_, _ = x.runner.Run(ctx, "docker", "rm", "-f", name)
}

// removeOldImages keeps the newest images of a repository, to go back to. Every deployment leaves one, and a disk that
// fills up is a failure nobody connects with the hundredth deployment.
func (x *delivery) removeOldImages(ctx context.Context, repository string) {
	outcome, err := x.runner.Run(ctx, "docker", "image", "ls", repository, "--format", "{{.Tag}}")
	if err != nil || !outcome.Passed {
		return
	}
	// Docker lists the newest first.
	for index, tag := range strings.Fields(outcome.Output) {
		if index >= keptVersions {
			_, _ = x.runner.Run(ctx, "docker", "image", "rm", repository+":"+tag)
		}
	}
}

func (x *delivery) containerLog(ctx context.Context, name string) string {
	outcome, _ := x.runner.Run(ctx, "docker", "logs", "--tail", "150", name)
	return outcome.Output
}

// awaitContainer watches one container until it works, has clearly failed, or the time is up.
func (x *delivery) awaitContainer(ctx context.Context, name string, hostPort int, wait time.Duration) WorkloadHealth {
	started := time.Now()
	health := WorkloadHealth{Kind: "container", Name: name, Detail: "it was never seen running"}
	for time.Since(started) < wait {
		outcome, err := x.runner.Run(ctx, "docker", "inspect", "--type", "container", "--format", "{{json .}}", name)
		var seen inspectedContainer
		if err == nil && outcome.Passed && json.Unmarshal([]byte(outcome.Output), &seen) == nil {
			ready, over, detail := judgeContainer(seen, time.Since(started), hostPort, x.spec.HealthPath)
			if ready && hostPort > 0 {
				if without := x.withoutItsPage([]int{hostPort}); without != "" {
					ready, over, detail = false, time.Since(started) > 20*time.Second, without
				}
			}
			health.Ready, health.Detail = ready, detail
			if ready || over {
				break
			}
			x.say(80, "%s: %s", name, detail)
		}
		select {
		case <-ctx.Done():
			health.Detail = "stopped waiting: " + ctx.Err().Error()
			health.WaitedSeconds = int(time.Since(started).Seconds())
			return health
		case <-time.After(2 * time.Second):
		}
	}
	health.WaitedSeconds = int(time.Since(started).Seconds())
	if health.Ready && hostPort > 0 {
		health.Detail = fmt.Sprintf("live at http://localhost:%d (%s)", hostPort, health.Detail)
	}
	return health
}

// judgeContainer decides what a container's state means: working, clearly broken, or not known yet.
func judgeContainer(seen inspectedContainer, age time.Duration, hostPort int, healthPath string) (ready, over bool, detail string) {
	state := seen.State
	switch {
	case state.Status == "exited" || state.Status == "dead":
		return false, true, fmt.Sprintf("it stopped with exit code %d%s", state.ExitCode, prefixed(" (", state.Error, ")"))
	case seen.RestartCount >= 2 || (state.Status == "restarting" && seen.RestartCount >= 1):
		return false, true, fmt.Sprintf("it keeps crashing: exit code %d, restarted %d times", state.ExitCode, seen.RestartCount)
	case state.Status != "running":
		return false, false, "it is " + state.Status
	}
	if state.Health != nil && state.Health.Status != "" && state.Health.Status != "none" {
		switch state.Health.Status {
		case "unhealthy":
			last := ""
			if n := len(state.Health.Log); n > 0 {
				last = lastLine(state.Health.Log[n-1].Output)
			}
			return false, true, "its health check fails" + prefixed(": ", last, "")
		case "starting":
			return false, false, "its health check has not passed yet"
		}
	}
	if hostPort > 0 {
		ok, said := answers(hostPort, healthPath)
		if missing := missingFromPage(hostPort, ok); missing != "" {
			return false, age > 20*time.Second, missing
		}
		return ok, false, said
	}
	// Nothing to ask, so staying up is the only sign there is. A program that fails on its first query takes a moment.
	if age < 10*time.Second {
		return false, false, "it is running; watching that it stays up"
	}
	return true, false, "running"
}

func prefixed(before, text, after string) string {
	if strings.TrimSpace(text) == "" {
		return ""
	}
	return before + strings.TrimSpace(text) + after
}

func withError(outcome validator.Outcome, err error) validator.Outcome {
	if err != nil {
		outcome.Output = strings.TrimSpace(outcome.Output + "\n" + err.Error())
	}
	return outcome
}
