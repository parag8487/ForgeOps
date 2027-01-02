// SPDX-License-Identifier: Apache-2.0

//go:build !windows

package autostart

import (
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

func TestItIsTurnedOnAndOff(t *testing.T) {
	home := t.TempDir()
	t.Setenv("HOME", home)
	t.Setenv("XDG_CONFIG_HOME", filepath.Join(home, ".config"))
	if runtime.GOOS == "linux" {
		// A systemd of its own: a test must not change what starts with somebody's computer.
		bin := t.TempDir()
		if err := os.WriteFile(filepath.Join(bin, "systemctl"), []byte("#!/bin/sh\necho \"$@\" >> \""+home+"/asked\"\n"), 0o755); err != nil { //nolint:gosec // G306
			t.Fatal(err)
		}
		t.Setenv("PATH", bin+":/usr/bin:/bin")
	}
	if said, err := Command(); err != nil || said != "" {
		t.Fatalf("before: %q, %v", said, err)
	}
	if err := On("/Users/me/A & B/forgeops-agent"); err != nil {
		t.Fatal(err)
	}
	path, err := Command()
	if err != nil || path == "" {
		t.Fatalf("%q, %v", path, err)
	}
	written, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	for _, want := range []string{"forgeops-agent", "run", "/opt/homebrew/bin"} {
		if !strings.Contains(string(written), want) {
			t.Errorf("%s is missing in\n%s", want, written)
		}
	}
	if runtime.GOOS == "darwin" {
		if said, err := exec.Command("plutil", "-lint", path).CombinedOutput(); err != nil {
			t.Errorf("macOS cannot read it: %s", said)
		}
	}
	if err := Off(); err != nil {
		t.Fatal(err)
	}
	if said, _ := Command(); said != "" {
		t.Errorf("after: %q", said)
	}
	if runtime.GOOS == "linux" {
		asked, _ := os.ReadFile(filepath.Join(home, "asked"))
		if string(asked) != "--user enable forgeops-agent.service\n--user disable forgeops-agent.service\n" {
			t.Errorf("systemd was asked for %q", asked)
		}
	}
}

func TestALinuxWithoutSystemdIsToldWhatToDo(t *testing.T) {
	if runtime.GOOS != "linux" {
		t.Skip("platform-only: this is about Linux")
	}
	home := t.TempDir()
	t.Setenv("HOME", home)
	t.Setenv("XDG_CONFIG_HOME", filepath.Join(home, ".config"))
	t.Setenv("PATH", t.TempDir())
	if err := On("/usr/local/bin/forgeops-agent"); err == nil || !strings.Contains(err.Error(), "run --background") {
		t.Fatalf("it said %v", err)
	}
	if said, _ := Command(); said != "" {
		t.Error("something was left behind")
	}
}
