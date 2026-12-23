// SPDX-License-Identifier: Apache-2.0

package cloud

import (
	"bufio"
	"context"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"time"
)

// OwnProfile is where a sign-in that was started from ForgeOps is kept, so that no profile of the user's is changed by it.
const OwnProfile = "forgeops"

// firstWithLogin is the AWS CLI that brought `aws login`.
var firstWithLogin = [2]int{2, 32}

// Logins is what this computer offers for reaching an account.
type Logins struct {
	// CLI is the version of the AWS CLI, empty when there is none. CanSignIn says that it is new enough for a browser sign-in.
	CLI       string    `json:"cli"`
	CanSignIn bool      `json:"can_sign_in"`
	Profiles  []Profile `json:"profiles"`
}

// Profile is a login somebody set up on this computer. Its secrets are not read.
type Profile struct {
	Name string `json:"name"`
	// Kind is browser, sso, role, key or program.
	Kind    string `json:"kind"`
	Region  string `json:"region,omitempty"`
	Account string `json:"account,omitempty"`
}

// FindLogins looks at the AWS configuration of this computer.
func FindLogins(ctx context.Context) Logins {
	found := Logins{Profiles: []Profile{}}
	found.CLI, found.CanSignIn = commandLine(ctx)
	home, _ := os.UserHomeDir()
	profiles := map[string]map[string]string{}
	for variable, file := range map[string]string{"AWS_CONFIG_FILE": "config", "AWS_SHARED_CREDENTIALS_FILE": "credentials"} {
		for name, settings := range profilesIn(nonEmpty(os.Getenv(variable), filepath.Join(home, ".aws", file))) {
			if profiles[name] == nil {
				profiles[name] = map[string]string{}
			}
			for key, value := range settings {
				profiles[name][key] = value
			}
		}
	}
	for name, settings := range profiles {
		if one := (Profile{Name: name, Kind: kindOf(settings), Region: settings["region"], Account: nonEmpty(settings["sso_account_id"],
			accountIn(nonEmpty(settings["role_arn"], settings["login_session"])))}); one.Kind != "" {
			found.Profiles = append(found.Profiles, one)
		}
	}
	sort.Slice(found.Profiles, func(a, b int) bool { return found.Profiles[a].Name < found.Profiles[b].Name })
	return found
}

func kindOf(settings map[string]string) string {
	for _, one := range [][2]string{{"login_session", "browser"}, {"sso_session", "sso"}, {"sso_start_url", "sso"}, {"role_arn", "role"},
		{"credential_process", "program"}, {"aws_access_key_id", "key"}} {
		if settings[one[0]] != "" {
			return one[1]
		}
	}
	return ""
}

func accountIn(arn string) string {
	if parts := strings.Split(arn, ":"); len(parts) > 4 {
		return parts[4]
	}
	return ""
}

// notRead are the settings that nobody asked about.
var notRead = map[string]bool{"aws_secret_access_key": true, "aws_session_token": true}

func profilesIn(path string) map[string]map[string]string {
	found := map[string]map[string]string{}
	file, err := os.Open(path) //nolint:gosec // the AWS configuration of the person this agent works for
	if err != nil {
		return found
	}
	defer func() { _ = file.Close() }()
	name := ""
	for lines := bufio.NewScanner(file); lines.Scan(); {
		line := strings.TrimSpace(lines.Text())
		if strings.HasPrefix(line, "[") && strings.HasSuffix(line, "]") {
			name = strings.TrimSpace(strings.Trim(line, "[]"))
			if kind, rest, two := strings.Cut(name, " "); two {
				if name = strings.TrimSpace(rest); kind != "profile" {
					name = "" // an sso-session or a list of endpoints
				}
			}
			continue
		}
		key, value, set := strings.Cut(line, "=")
		if key = strings.ToLower(strings.TrimSpace(key)); !set || name == "" || notRead[key] || strings.HasPrefix(line, "#") {
			continue
		}
		if found[name] == nil {
			found[name] = map[string]string{}
		}
		found[name][key] = strings.TrimSpace(value)
	}
	return found
}

var cliVersion = regexp.MustCompile(`aws-cli/((\d+)\.(\d+)\.\d+)`)

func commandLine(ctx context.Context) (version string, canSignIn bool) {
	ctx, cancel := context.WithTimeout(ctx, 20*time.Second)
	defer cancel()
	output, err := exec.CommandContext(ctx, "aws", "--version").CombinedOutput()
	if err != nil {
		return "", false
	}
	parts := cliVersion.FindStringSubmatch(string(output))
	if parts == nil {
		return "", false
	}
	major, _ := strconv.Atoi(parts[2])
	minor, _ := strconv.Atoi(parts[3])
	return parts[1], major > firstWithLogin[0] || major == firstWithLogin[0] && minor >= firstWithLogin[1]
}

// SignIn opens AWS's own sign-in page in the browser of this computer and waits until somebody has signed in there. What
// comes back are credentials for some hours, kept by the AWS CLI. ForgeOps never sees a password.
func SignIn(ctx context.Context, region string, say func(string)) error {
	version, able := commandLine(ctx)
	if version == "" {
		return errors.New("the AWS CLI is not installed on this computer, and the browser sign-in is a part of it. " + HowToGetTheCLI())
	}
	if !able {
		return fmt.Errorf("the AWS CLI on this computer is %s, and the browser sign-in came with %d.%d. %s", version, firstWithLogin[0], firstWithLogin[1], HowToGetTheCLI())
	}
	command := exec.CommandContext(ctx, "aws", "login", "--profile", OwnProfile, "--region", nonEmpty(region, anywhere)) //nolint:gosec // a region name
	// It asks before another person or account takes the place of the last one. In ForgeOps' own profile that is what
	// signing in again is for.
	command.Stdin = strings.NewReader("y\n")
	output, err := command.StdoutPipe()
	if err != nil {
		return err
	}
	command.Stderr = command.Stdout
	if err := command.Start(); err != nil {
		return err
	}
	last := ""
	for lines := bufio.NewScanner(output); lines.Scan(); {
		if line := strings.TrimSpace(lines.Text()); line != "" {
			last = line
			say(line)
		}
	}
	if err := command.Wait(); err != nil {
		if ctx.Err() != nil {
			return errors.New("nobody signed in, so it was given up. Try again when you are at this computer")
		}
		return fmt.Errorf("the sign-in did not work: %s", nonEmpty(last, err.Error()))
	}
	return nil
}
