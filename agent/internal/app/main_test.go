// SPDX-License-Identifier: Apache-2.0

package app

import (
	"context"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/zalando/go-keyring"

	"github.com/parag8487/ForgeOps/agent/internal/uninstall"
)

// TestMain keeps this package off the computer it runs on.
//
// Some of these tests run `uninstall --force` and `--wipe-credentials` through the real command. On 27 December 2026 that
// removed the installed agent of the person who ran them, and its pairing. So whatever these commands look for, they
// look for it in an empty home here, with a credential store that lives in memory.
func TestMain(m *testing.M) {
	home, err := os.MkdirTemp("", "forgeops-app-test-")
	if err != nil {
		fmt.Fprintln(os.Stderr, "no home for the tests:", err)
		os.Exit(1)
	}
	keyring.MockInit()
	for name, value := range map[string]string{
		"HOME": home, "USERPROFILE": home,
		"LOCALAPPDATA": filepath.Join(home, "local"), "APPDATA": filepath.Join(home, "roaming"),
		"XDG_CONFIG_HOME": filepath.Join(home, "config"), "XDG_CACHE_HOME": filepath.Join(home, "cache"),
		"ProgramFiles": filepath.Join(home, "programs"), "AGENT_STATE_DIR": "", "PATH": pathWithoutAgents(),
	} {
		if err := os.Setenv(name, value); err != nil {
			fmt.Fprintln(os.Stderr, "cannot set", name, err)
			os.Exit(1)
		}
	}
	code := 1
	if found := uninstall.DiscoverInstallations(context.Background()); len(found) > 0 {
		fmt.Fprintf(os.Stderr, "the tests would remove a real agent, so they do not run: %+v\n", found)
	} else {
		code = m.Run()
	}
	_ = os.RemoveAll(home)
	os.Exit(code)
}

// pathWithoutAgents is PATH without the folders that hold an installed agent. The rest stays: some tests need `git`.
func pathWithoutAgents() string {
	var kept []string
	for _, folder := range filepath.SplitList(os.Getenv("PATH")) {
		if _, err := os.Stat(filepath.Join(folder, uninstall.TargetBinaryName())); err != nil {
			kept = append(kept, folder)
		}
	}
	return strings.Join(kept, string(filepath.ListSeparator))
}

func TestTheseTestsCannotReachARealAgent(t *testing.T) {
	config, err := os.UserConfigDir()
	if err != nil {
		t.Fatalf("no config folder: %v", err)
	}
	for _, folder := range append(uninstall.KnownDefaultDirectories(), config) {
		if folder == "/usr/local/bin" || folder == "/usr/bin" || strings.HasPrefix(folder, "/opt/forgeops") {
			continue // fixed on Unix. TestMain does not start when an agent is in one of them.
		}
		if !strings.Contains(folder, "forgeops-app-test-") {
			t.Errorf("%s belongs to the person who runs the tests", folder)
		}
	}
}
