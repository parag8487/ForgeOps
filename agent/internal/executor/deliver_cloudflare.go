// SPDX-License-Identifier: Apache-2.0

package executor

// A website on Cloudflare Pages: its finished files, built here from the approved Dockerfile or taken from a folder.
//
// Cloudflare's own program, wrangler, sends them. It runs in a container, so nothing is installed on this computer, and it
// is given the token through its environment, never on a command line. Everything else is asked of Cloudflare's API.

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"time"

	"github.com/parag8487/ForgeOps/agent/internal/validator"
)

const (
	cloudflareAPI = "https://api.cloudflare.com/client/v4"
	// wranglerImage runs wrangler, whose version is pinned so that a delivery does the same thing tomorrow.
	wranglerImage   = "node:22-alpine"
	wranglerVersion = "wrangler@4"
	mainBranch      = "main"
	// wranglerFiles keeps what npm downloads for it, so that only the first website waits for that. npm checks each file
	// against its sum before it uses it, so a download that broke off does no harm.
	wranglerFiles = "forgeops-npm:/root/.npm/_cacache"
)

// cloudflareLogin is the token the user made at Cloudflare, and the account it is for.
type cloudflareLogin struct {
	Token     string `json:"token"`
	AccountID string `json:"account_id"`
	// API is another address of Cloudflare's API, for the tests.
	API string `json:"api,omitempty"`
}

var (
	pagesName       = regexp.MustCompile(`^[a-z0-9](?:[a-z0-9-]{0,56}[a-z0-9])?$`)
	errNothingThere = errors.New("cloudflare: there is no such thing")
)

func (x *delivery) cloudflare(ctx context.Context) (Result, error) {
	login, name := x.args.Cloudflare, x.spec.Site
	if login == nil || login.Token == "" || login.AccountID == "" {
		return x.failed("account", "No Cloudflare account is connected. Connect one in ForgeOps under Integrations, and deploy again.", validator.Outcome{})
	}
	x.secrets = append(x.secrets, login.Token)
	if !pagesName.MatchString(name) {
		return Result{}, fmt.Errorf("%w: %q is not the name of a website on Cloudflare Pages", ErrBadArgs, name)
	}
	if x.spec.Destroy {
		x.report.Destroys = true
		return x.removePages(ctx, *login, name)
	}
	if len(x.spec.Sites) != 1 {
		return Result{}, fmt.Errorf("%w: a delivery to Cloudflare Pages publishes one website, and %d are named", ErrBadArgs, len(x.spec.Sites))
	}
	if down := x.needDocker(ctx); down != nil {
		return x.failed("docker", "Docker is not running on this computer, and the website is built and sent with it. Start it and deploy again.", *down)
	}
	directory, forget, stopped, err := x.finishedFiles(ctx, x.spec.Sites[0])
	defer forget()
	if stopped != nil || err != nil {
		return orZero(stopped), err
	}
	if _, err := os.Stat(filepath.Join(directory, "index.html")); err != nil {
		return x.failed("website", "There is no index.html at the top of the finished files, so the address would show nothing. "+
			"Name the folder the build really writes its result to.", validator.Outcome{Output: listing(directory)})
	}
	name, made, err := login.website(ctx, name, x.args.ProjectID)
	if err == nil && made == nil {
		x.say(60, "making the website %s on Cloudflare Pages", name)
		made, err = login.ask(ctx, http.MethodPost, "/accounts/"+login.AccountID+"/pages/projects", newPages(name, x.args.ProjectID))
	}
	if err != nil {
		return x.failed("account", "Cloudflare did not let us publish: "+err.Error(), validator.Outcome{})
	}
	x.say(65, "sending the finished files to Cloudflare")
	if sent, err := x.wrangler(ctx, *login, directory, name); err != nil || !sent.Passed {
		return x.failed("website", "Cloudflare did not take the website.", withError(sent, err))
	}
	var site struct {
		Subdomain string   `json:"subdomain"`
		Domains   []string `json:"domains"`
	}
	_ = json.Unmarshal(made, &site)
	x.report.Address = "https://" + nonEmpty(site.Subdomain, name+".pages.dev")
	x.report.Applied = append(x.report.Applied, "cloudflare-pages/"+name)
	x.say(85, "asking %s", x.report.Address)
	ready, detail := x.online(ctx)
	x.report.Workloads = append(x.report.Workloads, WorkloadHealth{Kind: "website", Name: name, Ready: ready, Detail: detail})
	return x.finished()
}

// removePages takes the project's website away. One that ForgeOps did not make is never touched, whatever it is called.
func (x *delivery) removePages(ctx context.Context, login cloudflareLogin, name string) (Result, error) {
	name, made, err := login.website(ctx, name, x.args.ProjectID)
	if err == nil && made != nil {
		x.say(40, "removing %s from Cloudflare Pages", name)
		_, err = login.ask(ctx, http.MethodDelete, "/accounts/"+login.AccountID+"/pages/projects/"+name, nil)
	}
	if err != nil && !errors.Is(err, errNothingThere) {
		return x.failed("website", "The website could not be removed from Cloudflare: "+err.Error(), validator.Outcome{})
	}
	x.report.Healthy = true
	if made == nil {
		x.say(100, "nothing of this project is on Cloudflare Pages any more")
	} else {
		x.say(100, "%s is removed from Cloudflare Pages", name)
	}
	return x.result("applied")
}

// pagesMark is a setting of the website at Cloudflare that says which project of ForgeOps made it. The account may hold
// websites of the user with the same name, and a name alone would write over them, or delete them.
const pagesMark = "FORGEOPS_PROJECT"

func newPages(name, projectID string) map[string]any {
	mark := map[string]any{"env_vars": map[string]any{pagesMark: map[string]string{"type": "plain_text", "value": projectID}}}
	return map[string]any{"name": name, "production_branch": mainBranch, "deployment_configs": map[string]any{"production": mark}}
}

// website finds the one this project made. Without one, `made` is nil and `name` is free: the wished one, or the wished
// one with the start of the project's id when somebody else's website has it.
func (l cloudflareLogin) website(ctx context.Context, wished, projectID string) (name string, made json.RawMessage, err error) {
	if projectID == "" {
		return "", nil, errors.New("the project has no id")
	}
	short := strings.TrimRight(wished[:min(len(wished), 49)], "-")
	free := ""
	for _, name := range []string{wished, short + "-" + projectID[:min(len(projectID), 8)]} {
		found, err := l.ask(ctx, http.MethodGet, "/accounts/"+l.AccountID+"/pages/projects/"+name, nil)
		if errors.Is(err, errNothingThere) {
			if free == "" {
				free = name
			}
			continue
		}
		if err != nil {
			return "", nil, err
		}
		var site struct {
			Configs struct {
				Production struct {
					Vars map[string]struct {
						Value string `json:"value"`
					} `json:"env_vars"`
				} `json:"production"`
			} `json:"deployment_configs"`
		}
		_ = json.Unmarshal(found, &site)
		if site.Configs.Production.Vars[pagesMark].Value == projectID {
			return name, found, nil
		}
	}
	if free == "" {
		return "", nil, fmt.Errorf("the account has a website %s that ForgeOps did not make, and it stays as it is", wished)
	}
	return free, nil, nil
}

// finishedFiles are the files as visitors get them: a folder of the project, or one out of the image that builds them.
func (x *delivery) finishedFiles(ctx context.Context, site siteUpload) (directory string, forget func(), stopped *Result, err error) {
	forget = func() {}
	stop := func(phase, message string, outcome validator.Outcome) (string, func(), *Result, error) {
		result, err := x.failed(phase, message, outcome)
		return "", forget, &result, err
	}
	if site.Dockerfile == "" {
		directory, err = resolveModuleDirectory(x.d.root, site.Directory)
		return directory, forget, nil, err
	}
	if full := x.noRoom(); full != "" {
		return stop("docker", full, validator.Outcome{})
	}
	dockerfile, _, err := x.d.resolveTarget(site.Dockerfile)
	if err != nil {
		return "", forget, nil, err
	}
	image := "forgeops-" + sanitizeComposeProject(x.spec.Site) + "-site:latest"
	if outcome, err := x.build(ctx, dockerfile, site.Context, image); err != nil || !outcome.Passed {
		return stop("image build", "the website could not be built from "+site.Dockerfile, withError(outcome, err))
	}
	unneeded := func() { _, _ = x.runner.Run(context.WithoutCancel(ctx), "docker", "image", "rm", image) }
	forget = unneeded
	if directory, err = os.MkdirTemp("", "forgeops-site-"); err != nil {
		return "", forget, nil, err
	}
	forget = func() { _ = os.RemoveAll(directory); unneeded() }
	if output := x.copyOut(ctx, image, site.Path, directory); output != "" {
		return stop("website", "there is no "+site.Path+" in what "+site.Dockerfile+" builds", validator.Outcome{Output: output})
	}
	return directory, forget, nil, nil
}

func (x *delivery) wrangler(ctx context.Context, login cloudflareLogin, directory, name string) (validator.Outcome, error) {
	ctx, cancel := context.WithTimeout(ctx, 15*time.Minute)
	defer cancel()
	env := []string{"CLOUDFLARE_API_TOKEN=" + login.Token, "CLOUDFLARE_ACCOUNT_ID=" + login.AccountID}
	args := []string{"run", "--rm", "-e", "CLOUDFLARE_API_TOKEN", "-e", "CLOUDFLARE_ACCOUNT_ID", "-e", "WRANGLER_SEND_METRICS=false", "-e", "CI=true"}
	if login.API != "" {
		env = append(env, "CLOUDFLARE_API_BASE_URL="+login.API)
		args = append(args, "-e", "CLOUDFLARE_API_BASE_URL", "--add-host", "host.docker.internal:host-gateway")
	}
	args = append(args, "-v", directory+":/site:ro", "-v", wranglerFiles, "-w", "/tmp", wranglerImage,
		"npx", "--yes", wranglerVersion, "pages", "deploy", "/site", "--project-name", name, "--branch", mainBranch, "--commit-dirty=true")
	return (&validator.Runner{Dir: x.runner.Dir, Env: env}).RunWithStreaming(ctx, func(line string) {
		if clean := strings.TrimSpace(line); clean != "" {
			x.say(70, "[cloudflare] %s", clean)
		}
	}, "docker", args...)
}

// online asks the address until it shows the website. A new one is known everywhere after some seconds.
func (x *delivery) online(ctx context.Context) (bool, string) {
	client, deadline, last := &http.Client{Timeout: 15 * time.Second}, time.Now().Add(max(x.wait, 90*time.Second)), ""
	for {
		request, err := http.NewRequestWithContext(ctx, http.MethodGet, x.report.Address, nil)
		if err != nil {
			return false, err.Error()
		}
		if answer, err := client.Do(request); err != nil {
			last = err.Error()
		} else {
			_ = answer.Body.Close()
			if last = answer.Status; answer.StatusCode < 400 {
				return true, "answers with " + last
			}
		}
		if time.Now().After(deadline) || ctx.Err() != nil {
			return false, "it does not answer: " + last
		}
		select {
		case <-ctx.Done():
		case <-time.After(3 * time.Second):
		}
	}
}

// ask is one call of Cloudflare's API. What it says is wrong comes back as the error, without the token.
func (l cloudflareLogin) ask(ctx context.Context, method, path string, body any) (json.RawMessage, error) {
	var sent io.Reader
	if body != nil {
		encoded, err := json.Marshal(body)
		if err != nil {
			return nil, err
		}
		sent = bytes.NewReader(encoded)
	}
	ctx, cancel := context.WithTimeout(ctx, 60*time.Second)
	defer cancel()
	request, err := http.NewRequestWithContext(ctx, method, nonEmpty(l.API, cloudflareAPI)+path, sent)
	if err != nil {
		return nil, err
	}
	request.Header.Set("Authorization", "Bearer"+" "+l.Token)
	request.Header.Set("Content-Type", "application/json")
	answer, err := http.DefaultClient.Do(request)
	if err != nil {
		return nil, fmt.Errorf("it could not be reached: %w", err)
	}
	defer func() { _ = answer.Body.Close() }()
	var told struct {
		Success bool            `json:"success"`
		Result  json.RawMessage `json:"result"`
		Errors  []struct {
			Message string `json:"message"`
		} `json:"errors"`
	}
	_ = json.NewDecoder(io.LimitReader(answer.Body, 4<<20)).Decode(&told)
	if answer.StatusCode == http.StatusNotFound {
		return nil, errNothingThere
	}
	if answer.StatusCode >= 400 || !told.Success {
		said := []string{}
		for _, one := range told.Errors {
			said = append(said, one.Message)
		}
		return nil, errors.New(nonEmpty(strings.Join(said, "; "), answer.Status))
	}
	return told.Result, nil
}

// listing is what lies at the top of a folder, for somebody who has to name the right one.
func listing(directory string) string {
	entries, err := os.ReadDir(directory)
	if err != nil {
		return err.Error()
	}
	names := []string{"In it are:"}
	for i, entry := range entries {
		if i == 40 {
			names = append(names, "…")
			break
		}
		name := entry.Name()
		if entry.IsDir() {
			name += "/"
		}
		names = append(names, name)
	}
	return strings.Join(names, "\n")
}
