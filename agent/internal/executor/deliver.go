// SPDX-License-Identifier: Apache-2.0

package executor

// Delivering a plan's step with exactly the files that were approved.
//
// NOTHING HERE WRITES A FILE THE PLAN NAMES, OR CHANGES ONE. This package used to "heal" a Dockerfile before building it
// and to invent one when there was none, so what ran was not what anybody had approved, and an error message was about a
// file nobody could see. A file that does not work is reported with the exact output, and the engineer corrects it where
// the user can read the change.
//
// A failure is a RESULT and not an error: the phase, the command, its output and the containers' own logs are what the
// next attempt is made from, and an error return carries one line.

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"maps"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"sort"
	"strings"
	"time"

	"github.com/parag8487/ForgeOps/agent/internal/cloud"
	"github.com/parag8487/ForgeOps/agent/internal/validator"
)

// deliverySpec is one step of a plan, as the signed envelope carries it.
type deliverySpec struct {
	// Kind is docker, compose, kubernetes, helm or cloudflare. Empty means "work it out from the first file".
	Kind string `json:"kind,omitempty"`
	// Context is docker's build context, relative to the workspace. Empty means the workspace.
	Context       string `json:"context,omitempty"`
	ContainerPort int    `json:"container_port,omitempty"`
	HostPort      int    `json:"host_port,omitempty"`
	HealthPath    string `json:"health_path,omitempty"`
	// Page says that the project has a page for visitors, so one of the addresses has to show it.
	Page bool `json:"page,omitempty"`
	// Volumes are directories in docker's container whose contents outlive it.
	Volumes []string `json:"volumes,omitempty"`
	Release string   `json:"release,omitempty"`
	// Directory is the chart directory of a helm step.
	Directory string `json:"directory,omitempty"`
	// Environment holds the NAMES of the variables the user supplies, in the project's .env or in ForgeOps.
	Environment []string `json:"environment,omitempty"`
	// Secret is the Kubernetes Secret a cluster step reads them from.
	Secret string `json:"secret,omitempty"`
	// Images are built from this project before a cluster step, under the names the manifests use.
	Images []imageBuild `json:"images,omitempty"`
	// Versions are the images of an earlier deployment to go back to, by their names in its report. Nothing is built then.
	Versions map[string]string `json:"versions,omitempty"`
	// Sites and Site are the finished files of a website, and its name on Cloudflare Pages.
	Sites []siteUpload `json:"sites,omitempty"`
	Site  string       `json:"site,omitempty"`
	// Destroy takes down what this step has started, and leaves what it has stored.
	Destroy bool `json:"destroy,omitempty"`
}

type imageBuild struct {
	Name       string `json:"name"`
	Dockerfile string `json:"dockerfile"`
	Context    string `json:"context,omitempty"`
	// Platform is what it has to run on, such as linux/arm64. Empty means this computer's own.
	Platform string `json:"platform,omitempty"`
}

const (
	// A report has to fit one frame, and the end of an output is where the reason is.
	maxOutputTail = 24 * 1024
	maxLogTail    = 8 * 1024
	maxLogSources = 4
	stageDeploy   = "deployment.apply_manifests"
)

// delivery is one step in progress.
type delivery struct {
	d      *dispatcher
	args   deploymentArgs
	spec   deliverySpec
	sink   ProgressSink
	runner *validator.Runner
	report DeploymentReport
	// values are what this deployment runs with. stored are the ones among them that came from ForgeOps.
	values, stored map[string]string
	// secrets are the values that must not appear in anything reported.
	secrets []string
	wait    time.Duration
	// stage is the operation this belongs to, as the progress names it.
	stage string
	// rebuilt are the images that are not what they were under the same name before.
	rebuilt map[string]bool
}

func newDelivery(d *dispatcher, args deploymentArgs, spec deliverySpec, sink ProgressSink) *delivery {
	wait := healthTimeout(args.HealthTimeoutSeconds)
	return &delivery{
		d: d, args: args, spec: spec, sink: sink, wait: wait, stage: stageDeploy,
		runner: &validator.Runner{Dir: d.root},
		report: DeploymentReport{
			DeploymentID: args.DeploymentID, Kind: spec.Kind, Namespace: args.Namespace,
			EnvironmentName: args.EnvironmentName, Files: args.Manifests,
		},
	}
}

func (x *delivery) say(percent int, format string, values ...any) {
	x.sink.Progress(percent, x.stage, x.masked(fmt.Sprintf(format, values...)))
}

// masked removes the values of the project's own secrets from text that leaves this machine.
func (x *delivery) masked(text string) string {
	for _, secret := range x.secrets {
		text = strings.ReplaceAll(text, secret, "***")
	}
	return text
}

// recordFiles notes the digest of every file as it was read, so "what ran" can be compared with "what was approved".
func (x *delivery) recordFiles(paths []string) {
	x.report.FileDigests = map[string]string{}
	for i, abs := range paths {
		if body, err := os.ReadFile(abs); err == nil && i < len(x.args.Manifests) {
			sum := sha256.Sum256(body)
			x.report.FileDigests[x.args.Manifests[i]] = hex.EncodeToString(sum[:])
		}
	}
}

// failed ends the step with everything the next attempt needs.
func (x *delivery) failed(phase, message string, outcome validator.Outcome) (Result, error) {
	x.report.Phase = phase
	x.report.Error = x.masked(message)
	x.report.Command = x.masked(strings.Join(outcome.Command, " "))
	x.report.Output = x.masked(tailOf(outcome.Output, maxOutputTail))
	x.report.Healthy = false
	x.say(100, "%s failed: %s", phase, lastLine(message))
	return x.result("failed")
}

func (x *delivery) finished() (Result, error) {
	x.report.Healthy = len(x.report.Workloads) > 0
	for _, w := range x.report.Workloads {
		if !w.Ready {
			x.report.Healthy = false
		}
	}
	if x.report.Healthy {
		x.say(100, "running: %s", nonEmpty(x.report.Address, fmt.Sprintf("%d workload(s)", len(x.report.Workloads))))
		return x.result("applied")
	}
	x.report.Phase = "start"
	if x.report.Error == "" {
		x.report.Error = "it was started and did not become healthy: " + notReady(x.report.Workloads)
	}
	x.say(100, "%s", x.report.Error)
	return x.result("degraded")
}

func (x *delivery) result(status string) (Result, error) {
	encoded, err := json.Marshal(x.report)
	if err != nil {
		return Result{}, fmt.Errorf("executor: unencodable deployment report: %w", err)
	}
	return Result{Status: status, Output: string(encoded)}, nil
}

func (x *delivery) keepLog(name, log string) {
	log = strings.TrimSpace(log)
	if log == "" || len(x.report.Logs) >= maxLogSources {
		return
	}
	if x.report.Logs == nil {
		x.report.Logs = map[string]string{}
	}
	x.report.Logs[name] = x.masked(tailOf(log, maxLogTail))
}

// run executes a tool, passing each line of its output on as it appears.
func (x *delivery) run(ctx context.Context, percent int, tool string, args ...string) (validator.Outcome, error) {
	return x.runner.RunWithStreaming(ctx, func(line string) {
		if clean := strings.TrimSpace(line); clean != "" {
			x.say(percent, "[%s] %s", tool, clean)
		}
	}, tool, args...)
}

// needDocker reports why nothing can be built here, or nil.
func (x *delivery) needDocker(ctx context.Context) *validator.Outcome {
	if _, err := x.runner.Look("docker"); err != nil {
		return &validator.Outcome{Output: "Docker is not installed on this computer, or is not on the PATH of the agent."}
	}
	checkCtx, cancel := context.WithTimeout(ctx, 30*time.Second)
	defer cancel()
	outcome, err := x.runner.Run(checkCtx, "docker", "version", "--format", "{{.Server.Version}}")
	if err != nil || !outcome.Passed {
		if outcome.Output == "" && err != nil {
			outcome.Output = err.Error()
		}
		return &outcome
	}
	return nil
}

// ── what the user supplies ───────────────────────────────────────────────────────

// environment collects the values this deployment runs with: the project's own `.env`, and over those what ForgeOps holds
// for the environment. It names the ones the plan needs and nobody supplied. A value reaches a tool through its
// environment or its input, never on a command line, where every user of the machine could read it.
func (x *delivery) environment() (envFile string, missing []string) {
	x.values, x.stored = map[string]string{}, map[string]string{}
	candidate := filepath.Join(x.d.root, ".env")
	if body, err := os.ReadFile(candidate); err == nil {
		envFile = candidate
		maps.Copy(x.values, parseEnvFile(string(body)))
	}
	maps.Copy(x.stored, x.d.secrets.env(x.args.ProjectID))
	maps.Copy(x.stored, x.args.Variables)
	maps.Copy(x.values, x.stored)
	x.secrets = nil
	for _, value := range x.values {
		// Shorter values are ports, flags and words; masking those would make a log unreadable.
		if len(value) >= 8 {
			x.secrets = append(x.secrets, value)
		}
	}
	sort.Slice(x.secrets, func(i, j int) bool { return len(x.secrets[i]) > len(x.secrets[j]) })
	for _, name := range x.spec.Environment {
		if x.values[name] == "" {
			missing = append(missing, name)
		}
	}
	sort.Strings(missing)
	return envFile, missing
}

// dockerVariables hands every value to a container by its name. Docker's own `--env-file` is not used, because it takes
// the quotes around a value for a part of it.
func (x *delivery) dockerVariables() (flags, env []string) {
	for _, name := range slices.Sorted(maps.Keys(x.values)) {
		if steersDocker(name) {
			flags = append(flags, "-e", name+"="+x.values[name])
			continue
		}
		flags = append(flags, "-e", name)
		env = append(env, name+"="+x.values[name])
	}
	return flags, env
}

// steersDocker reports whether a variable, placed in the environment of a command, would change what the command itself
// does. An application may well have one, and it is meant for the application only.
func steersDocker(name string) bool {
	upper := strings.ToUpper(name)
	if _, decidesWhatRuns := refusedSecretKeys[upper]; decidesWhatRuns {
		return true
	}
	for _, prefix := range []string{"DOCKER_", "COMPOSE_", "BUILDKIT_", "BUILDX_"} {
		if strings.HasPrefix(upper, prefix) {
			return true
		}
	}
	switch upper {
	case "HOME", "USERPROFILE", "TEMP", "TMP", "TMPDIR", "PATHEXT", "COMSPEC", "SYSTEMROOT", "PROGRAMDATA", "PROGRAMFILES", "APPDATA", "LOCALAPPDATA":
		return true
	}
	return false
}

var (
	envName      = regexp.MustCompile(`^[A-Za-z_][A-Za-z0-9_.-]*$`)
	envReference = regexp.MustCompile(`\$\{([A-Za-z_][A-Za-z0-9_]*)\}`)
	envEscapes   = strings.NewReplacer(`\n`, "\n", `\r`, "\r", `\t`, "\t", `\"`, `"`, `\$`, "$", `\\`, `\`)
)

// parseEnvFile reads a `.env` the way the libraries applications use read it: quotes are not part of a value, a quoted
// value may span lines, and `${NAME}` is the value of a variable defined above.
func parseEnvFile(body string) map[string]string {
	values := map[string]string{}
	rest := strings.ReplaceAll(body, "\r\n", "\n")
	for rest != "" {
		var line string
		line, rest, _ = strings.Cut(rest, "\n")
		line = strings.TrimPrefix(strings.TrimSpace(line), "export ")
		name, value, found := strings.Cut(line, "=")
		name, value = strings.TrimSpace(name), strings.TrimSpace(value)
		if !found || !envName.MatchString(name) {
			continue
		}
		quote := ""
		if value != "" && strings.ContainsAny(value[:1], "\"'`") {
			quote = value[:1]
		}
		if quote == "" {
			if at := strings.Index(value, " #"); at >= 0 {
				value = strings.TrimSpace(value[:at])
			}
		} else if inside, _, closed := cutQuoted(value[1:], quote); closed {
			value = inside
		} else if inside, after, closed := cutQuoted(value[1:]+"\n"+rest, quote); closed {
			value = inside
			_, rest, _ = strings.Cut(after, "\n")
		}
		if quote == `"` {
			value = envEscapes.Replace(value)
		}
		if quote != "'" {
			value = envReference.ReplaceAllStringFunc(value, func(reference string) string {
				if known, ok := values[reference[2:len(reference)-1]]; ok {
					return known
				}
				return reference
			})
		}
		values[name] = value
	}
	return values
}

// cutQuoted splits text at the quote that ends it, which is the first one that is not escaped.
func cutQuoted(text, quote string) (inside, after string, closed bool) {
	for at := 0; at < len(text); at++ {
		if text[at] == '\\' && quote == `"` {
			at++
			continue
		}
		if text[at:at+1] == quote {
			return text[:at], text[at+1:], true
		}
	}
	return "", "", false
}

func missingVariables(names []string) string {
	return fmt.Sprintf("these variables have no value on this computer: %s. Add them to the project's .env file, or to the "+
		"environment's variables in ForgeOps, and deploy again.", strings.Join(names, ", "))
}

// ── base images ──────────────────────────────────────────────────────────────────

// pullBaseImages fetches what a build starts from, so a slow registry shows up as itself and not as a stuck build.
func (x *delivery) pullBaseImages(ctx context.Context, images []string) {
	seen := map[string]bool{}
	for _, image := range images {
		if image == "" || strings.Contains(image, "$") || seen[image] {
			continue
		}
		seen[image] = true
		prePullImage(ctx, x.runner, image, x.sink)
	}
}

// ── is it answering ──────────────────────────────────────────────────────────────

// answers asks a published port whether anything is listening behind it.
//
// A TCP CONNECTION PROVES NOTHING HERE. Docker's own proxy accepts it whether or not the container listens, and closes it
// a moment later, which a browser shows as an empty response. So an HTTP answer counts, and otherwise a connection that
// is still open, or that speaks first, does: that is a database or another protocol.
func answers(port int, path string) (ok bool, detail string) {
	address := fmt.Sprintf("127.0.0.1:%d", port)
	if !strings.HasPrefix(path, "/") {
		path = "/" + path
	}
	client := &http.Client{
		Timeout:       4 * time.Second,
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}
	request, err := http.NewRequestWithContext(context.Background(), http.MethodGet, "http://"+address+path, nil)
	if err != nil {
		return false, err.Error()
	}
	request.Host = fmt.Sprintf("localhost:%d", port) // what a browser on this computer calls it
	response, err := client.Do(request)
	if err == nil {
		_, _ = io.CopyN(io.Discard, response.Body, 512)
		_ = response.Body.Close()
		detail = fmt.Sprintf("answers %s with HTTP %d", path, response.StatusCode)
		if path != "/" {
			return response.StatusCode < 400, detail
		}
		// Many services answer their root with 404 and work perfectly. A 5xx is the service saying it does not.
		return response.StatusCode < 500, detail
	}
	connection, dialErr := net.DialTimeout("tcp", address, 2*time.Second)
	if dialErr != nil {
		return false, fmt.Sprintf("nothing answers on port %d", port)
	}
	defer func() { _ = connection.Close() }()
	_ = connection.SetReadDeadline(time.Now().Add(700 * time.Millisecond))
	read, readErr := connection.Read(make([]byte, 1))
	var timeout net.Error
	if read > 0 || (asNetError(readErr, &timeout) && timeout.Timeout()) {
		return true, fmt.Sprintf("accepts connections on port %d", port)
	}
	return false, fmt.Sprintf("port %d closes every connection, so nothing listens behind it", port)
}

// missingFromPage looks at the page behind a port that answers. See `cloud.MissingFromPage`.
func missingFromPage(port int, answers bool) string {
	if !answers {
		return ""
	}
	return cloud.MissingFromPage(context.Background(), fmt.Sprintf("http://localhost:%d/", port))
}

// withoutItsPage looks for the project's page at the addresses that were published, and says what visitors get instead.
func (x *delivery) withoutItsPage(ports []int) string {
	if !x.spec.Page || len(ports) == 0 {
		return ""
	}
	var instead []string
	for _, port := range ports {
		address := fmt.Sprintf("http://localhost:%d/", port)
		shows, what := cloud.ShowsPage(context.Background(), address)
		if shows {
			return ""
		}
		instead = append(instead, address+" answers with "+what)
	}
	return "the project has a page for visitors, and no address shows it: " + strings.Join(instead, ", ")
}

func asNetError(err error, target *net.Error) bool {
	if err == nil {
		return false
	}
	found, ok := err.(net.Error)
	if ok {
		*target = found
	}
	return ok
}

// freePort is `wanted` when it can be bound, otherwise the next one that can.
func freePort(wanted int) int {
	for port := wanted; port < wanted+200 && port <= 65535; port++ {
		if hostPortFree(port) {
			return port
		}
	}
	return wanted
}

// hostPortFree reports whether a TCP port on this machine can be bound right now.
func hostPortFree(port int) bool {
	for _, host := range []string{"", "127.0.0.1"} {
		listener, err := net.Listen("tcp", fmt.Sprintf("%s:%d", host, port))
		if err != nil {
			return false
		}
		_ = listener.Close()
	}
	return true
}

// ── small text helpers ───────────────────────────────────────────────────────────

func tailOf(text string, limit int) string {
	if len(text) <= limit {
		return text
	}
	return fmt.Sprintf("[%d earlier bytes left out]\n%s", len(text)-limit, text[len(text)-limit:])
}

func nonEmpty(values ...string) string {
	for _, value := range values {
		if value != "" {
			return value
		}
	}
	return ""
}

func notReady(workloads []WorkloadHealth) string {
	var parts []string
	for _, w := range workloads {
		if !w.Ready {
			parts = append(parts, w.Name+": "+w.Detail)
		}
	}
	if len(parts) == 0 {
		return "nothing is running"
	}
	return strings.Join(parts, "; ")
}

// workspaceName identifies this workspace's containers, so two projects can never replace each other's.
func (x *delivery) workspaceName() string {
	name := sanitizeComposeProject(filepath.Base(x.d.root))
	if name == "" || name == "project" {
		sum := sha256.Sum256([]byte(strings.ToLower(filepath.Clean(x.d.root))))
		name = "forgeops-" + hex.EncodeToString(sum[:])[:10]
	}
	return name
}
