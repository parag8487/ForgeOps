// SPDX-License-Identifier: Apache-2.0

package executor

import (
	"context"
	"encoding/json"
	"fmt"
	"maps"
	"os"
	"path/filepath"
	"slices"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/parag8487/ForgeOps/agent/internal/validator"
)

// composeModel is what `docker compose config --format json` says the files mean once they are put together.
type composeModel struct {
	Services map[string]struct {
		Image string `json:"image"`
		Build *struct {
			Context    string `json:"context"`
			Dockerfile string `json:"dockerfile"`
		} `json:"build"`
		Ports []struct {
			Target    int    `json:"target"`
			Published string `json:"published"`
			Protocol  string `json:"protocol"`
		} `json:"ports"`
	} `json:"services"`
}

// composeRow is one container as `docker compose ps -a` lists it.
type composeRow struct {
	Name       string `json:"Name"`
	Service    string `json:"Service"`
	State      string `json:"State"`
	Status     string `json:"Status"`
	Health     string `json:"Health"`
	ExitCode   int    `json:"ExitCode"`
	Publishers []struct {
		TargetPort    int    `json:"TargetPort"`
		PublishedPort int    `json:"PublishedPort"`
		Protocol      string `json:"Protocol"`
	} `json:"Publishers"`
}

// compose brings up what the approved files describe, in the order they are named.
func (x *delivery) compose(ctx context.Context, files []string) (Result, error) {
	if down := x.needDocker(ctx); down != nil {
		return x.failed("docker", "Docker is not running on this computer. Start it and deploy again.", *down)
	}
	if full := x.noRoom(); full != "" {
		return x.failed("docker", full, validator.Outcome{})
	}
	envFile, missing := x.environment()
	if len(missing) > 0 && !x.spec.Destroy {
		return x.failed("configuration", missingVariables(missing), validator.Outcome{})
	}
	for _, name := range slices.Sorted(maps.Keys(x.stored)) {
		if steersDocker(name) {
			x.say(12, "%s is not given to Compose, because it would change what docker itself does", name)
			continue
		}
		x.runner.Env = append(x.runner.Env, name+"="+x.stored[name])
	}
	project := x.workspaceName()
	x.report.Stack = project
	base := []string{"compose", "-p", project}
	// Compose looks for `.env` beside the file. The project's own is at its root, which is where the user put it.
	beside := filepath.Join(filepath.Dir(files[0]), ".env")
	if _, err := os.Stat(beside); err == nil && beside != envFile {
		base = append(base, "--env-file", beside)
	}
	if envFile != "" {
		base = append(base, "--env-file", envFile)
	}
	for _, file := range files {
		base = append(base, "-f", file)
	}
	with := func(args ...string) []string { return append(append([]string{}, base...), args...) }

	outcome, err := x.runner.Run(ctx, "docker", with("config", "--format", "json")...)
	if err != nil || !outcome.Passed {
		return x.failed("compose file", "Docker Compose does not accept the file", withError(outcome, err))
	}
	model, decodeErr := decodeComposeModel(outcome.Output)
	if decodeErr != nil {
		return x.failed("compose file", "the meaning of the Compose file could not be read: "+decodeErr.Error(), validator.Outcome{Command: outcome.Command})
	}
	if x.spec.Destroy {
		if outcome, err = x.run(ctx, 60, "docker", with("down", "--remove-orphans", "--rmi", "local")...); err != nil || !outcome.Passed {
			return x.failed("take down", "the stack could not be taken down", withError(outcome, err))
		}
		for name := range builtServices(project, model) {
			x.removeImages(ctx, x.keptRepository(name))
		}
		return x.takenDown(ctx, "the stack "+project, x.volumesOf(project+"_"))
	}
	if taken := x.takenPorts(ctx, project, model); len(taken) > 0 {
		return x.failed("ports", strings.Join(taken, "\n"), validator.Outcome{})
	}

	var images []string
	own, back := builtServices(project, model), 0
	for name, image := range own {
		went, result, stop, err := x.goBack(ctx, name, image)
		if stop {
			return result, err
		}
		if went {
			back++
		}
	}
	builds := back < len(own)
	for _, service := range model.Services {
		if service.Build == nil {
			images = append(images, service.Image)
			continue
		}
		if !builds {
			continue
		}
		images = append(images, parseDockerfileImages(filepath.Join(service.Build.Context, nonEmpty(service.Build.Dockerfile, "Dockerfile")))...)
	}
	sort.Strings(images)
	x.pullBaseImages(ctx, images)

	if builds {
		for attempt := 1; attempt <= 3; attempt++ {
			x.say(50, "building the images of %s", filepath.Base(files[0]))
			outcome, err = x.run(ctx, 55, "docker", append([]string{"compose", "--progress=plain"}, with("build")[1:]...)...)
			if err != nil || outcome.Passed || ClassifyError("build", outcome.ExitCode, outcome.Output, "").Class != ErrorClassTransient {
				break
			}
			x.say(50, "the network failed during the build; trying again")
			time.Sleep(time.Duration(attempt*4) * time.Second)
		}
		if err != nil || !outcome.Passed {
			return x.failed("image build", "an image of the stack could not be built", withError(outcome, err))
		}
		for name, image := range own {
			x.keep(ctx, name, image)
		}
	}

	x.say(75, "starting the stack %s", project)
	// `--no-build`, because what is started has to be what was just built.
	outcome, err = x.run(ctx, 75, "docker", with("up", "-d", "--no-build", "--remove-orphans")...)
	if err != nil || !outcome.Passed {
		// Compose only says that something it waited for did not work. Which one, and why, is in the containers.
		seen, _ := x.runner.Run(ctx, "docker", with("ps", "-a", "--format", "json")...)
		rows := composeRows(seen.Output)
		x.report.Workloads, _ = x.judgeStack(rows, 0)
		fallen, reason := stoppedWithError(rows)
		x.collectComposeLogs(ctx, with, fallen)
		return x.failed("container start", "the stack could not be started"+reason, withError(outcome, err))
	}
	x.awaitStack(ctx, with)
	return x.finished()
}

func decodeComposeModel(output string) (composeModel, error) {
	var model composeModel
	// Warnings about unset variables come before the document.
	start := strings.Index(output, "{")
	if start < 0 {
		return model, fmt.Errorf("no document in %q", lastLine(output))
	}
	return model, json.Unmarshal([]byte(output[start:]), &model)
}

// takenPorts names every host port the stack wants that something else on this computer holds. The file is not changed
// to avoid them: which port a service is published on is written in a file somebody approved.
func (x *delivery) takenPorts(ctx context.Context, project string, model composeModel) []string {
	own := map[int]bool{}
	if outcome, err := x.runner.Run(ctx, "docker", "ps", "--filter", "label=com.docker.compose.project="+project, "--format", "{{.Ports}}"); err == nil {
		for port := range publishedPorts(outcome.Output) {
			own[port] = true
		}
	}
	holders := map[int]string{}
	if outcome, err := x.runner.Run(ctx, "docker", "ps", "--format", "{{.Names}}\t{{.Ports}}"); err == nil {
		for _, line := range strings.Split(outcome.Output, "\n") {
			name, ports, _ := strings.Cut(line, "\t")
			for port := range publishedPorts(ports) {
				holders[port] = "the container " + name
			}
		}
	}
	var taken []string
	for name, service := range model.Services {
		for _, port := range service.Ports {
			published, err := strconv.Atoi(port.Published)
			if err != nil || published == 0 || port.Protocol == "udp" || own[published] || hostPortFree(published) {
				continue
			}
			taken = append(taken, fmt.Sprintf("port %d, which the service %s publishes, is already used on this computer by %s; port %d is free",
				published, name, nonEmpty(holders[published], "another program"), freePort(published+1)))
		}
	}
	sort.Strings(taken)
	return taken
}

func publishedPorts(text string) map[int]bool {
	found := map[int]bool{}
	for _, part := range strings.FieldsFunc(text, func(r rune) bool { return r == ',' || r == ' ' || r == '\n' }) {
		host, _, mapped := strings.Cut(part, "->")
		if !mapped {
			continue
		}
		if port, err := strconv.Atoi(host[strings.LastIndex(host, ":")+1:]); err == nil {
			found[port] = true
		}
	}
	return found
}

// awaitStack watches every service until all work, one has clearly failed, or the time is up.
func (x *delivery) awaitStack(ctx context.Context, with func(...string) []string) {
	started := time.Now()
	for {
		outcome, err := x.runner.Run(ctx, "docker", with("ps", "-a", "--format", "json")...)
		if err == nil && outcome.Passed {
			rows := composeRows(outcome.Output)
			workloads, over := x.judgeStack(rows, time.Since(started))
			if len(workloads) > 0 && len(unready(workloads)) == 0 {
				if without := x.withoutItsPage(portsOf(rows)); without != "" {
					workloads = append(workloads, WorkloadHealth{Kind: "page", Name: "page", Detail: without})
					over = time.Since(started) > 20*time.Second
				}
			}
			if len(workloads) > 0 {
				x.report.Workloads = workloads
				if over || len(unready(workloads)) == 0 {
					break
				}
				x.say(85, "%s", notReady(workloads))
			}
		}
		if time.Since(started) >= x.wait || ctx.Err() != nil {
			break
		}
		time.Sleep(2 * time.Second)
	}
	containers := slices.DeleteFunc(slices.Clone(x.report.Workloads), func(w WorkloadHealth) bool { return w.Kind == "page" })
	for _, w := range containers {
		x.report.Applied = append(x.report.Applied, "container/"+w.Name)
	}
	if len(unready(x.report.Workloads)) > 0 || len(x.report.Workloads) == 0 {
		// A page that nobody shows can be the fault of any of them.
		x.collectComposeLogs(ctx, with, unready(containers))
	}
}

// portsOf are the ports of this computer that lead into the stack.
func portsOf(rows []composeRow) (ports []int) {
	for _, row := range rows {
		for _, publisher := range row.Publishers {
			if publisher.PublishedPort > 0 && publisher.Protocol != "udp" && !slices.Contains(ports, publisher.PublishedPort) {
				ports = append(ports, publisher.PublishedPort)
			}
		}
	}
	return ports
}

// composeRows reads the list in either form Compose has printed it: one object per line, or one array.
func composeRows(output string) []composeRow {
	var rows []composeRow
	trimmed := strings.TrimSpace(output)
	if strings.HasPrefix(trimmed, "[") {
		_ = json.Unmarshal([]byte(trimmed), &rows)
		return rows
	}
	_ = decodeJSONLines(output, func(raw json.RawMessage) error {
		var row composeRow
		if json.Unmarshal(raw, &row) == nil && row.Name != "" {
			rows = append(rows, row)
		}
		return nil
	})
	return rows
}

// judgeStack decides what the state of every container means. `over` is true when waiting longer cannot help.
func (x *delivery) judgeStack(rows []composeRow, age time.Duration) (workloads []WorkloadHealth, over bool) {
	for _, row := range rows {
		published := 0
		for _, publisher := range row.Publishers {
			if publisher.PublishedPort > 0 && publisher.Protocol != "udp" {
				published = publisher.PublishedPort
				break
			}
		}
		health := WorkloadHealth{Kind: "container", Name: nonEmpty(row.Service, row.Name), WaitedSeconds: int(age.Seconds())}
		switch {
		case row.State == "exited" && row.ExitCode == 0 && published == 0:
			// A migration, or any other job that runs once. Finishing is what it is for.
			health.Ready, health.Detail = true, "finished"
		case row.State == "exited" || row.State == "dead":
			health.Detail, over = fmt.Sprintf("it stopped with exit code %d", row.ExitCode), true
		case row.State == "restarting":
			health.Detail, over = "it keeps crashing: "+row.Status, age > 15*time.Second
		case row.State != "running":
			health.Detail = "it is " + nonEmpty(row.State, "not started")
		case row.Health == "unhealthy":
			health.Detail, over = "its health check fails", true
		case row.Health == "starting":
			health.Detail = "its health check has not passed yet"
		case published > 0:
			path := ""
			if published == x.spec.HostPort || len(rows) == 1 {
				path = x.spec.HealthPath
			}
			health.Ready, health.Detail = answers(published, path)
			if missing := missingFromPage(published, health.Ready); missing != "" {
				// It may still be building them. Later than this it is as good as it gets.
				health.Ready, health.Detail, over = false, missing, over || age > 20*time.Second
			}
			if health.Ready {
				address := fmt.Sprintf("http://localhost:%d", published)
				health.Detail = fmt.Sprintf("live at %s (%s)", address, health.Detail)
				if strings.Contains(health.Detail, "HTTP") && x.report.Address == "" {
					x.report.Address = address
				}
			}
		case row.Health == "healthy" || age >= 10*time.Second:
			health.Ready, health.Detail = true, "running"
		default:
			health.Detail = "it is running; watching that it stays up"
		}
		workloads = append(workloads, health)
	}
	sort.Slice(workloads, func(i, j int) bool { return workloads[i].Name < workloads[j].Name })
	return workloads, over
}

// stoppedWithError names the services that ended with an error. What never started because of them is not the reason.
func stoppedWithError(rows []composeRow) (names []string, reason string) {
	for _, row := range rows {
		if (row.State == "exited" || row.State == "dead") && row.ExitCode != 0 {
			name := nonEmpty(row.Service, row.Name)
			names = append(names, name)
			reason += fmt.Sprintf("; %s stopped with exit code %d", name, row.ExitCode)
		}
	}
	return names, strings.Replace(reason, ";", ":", 1)
}

func unready(workloads []WorkloadHealth) (names []string) {
	for _, w := range workloads {
		if !w.Ready {
			names = append(names, w.Name)
		}
	}
	return names
}

// collectComposeLogs keeps the log of the services that do not work, or of all of them when it is not known which.
func (x *delivery) collectComposeLogs(ctx context.Context, with func(...string) []string, names []string) {
	if len(names) == 0 {
		outcome, _ := x.runner.Run(ctx, "docker", with("logs", "--no-color", "--tail", "120")...)
		x.keepLog("all services", outcome.Output)
		return
	}
	for _, name := range names {
		outcome, _ := x.runner.Run(ctx, "docker", with("logs", "--no-color", "--no-log-prefix", "--tail", "150", name)...)
		x.keepLog(name, outcome.Output)
	}
}
