// SPDX-License-Identifier: Apache-2.0

package iac

import (
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"time"
)

// A provider that was fetched and checked once is on this computer, and OpenTofu fetches it again for the next module all
// the same: only a module's own lock file tells it that the copy in its cache is the right one. For AWS that is 170 MB. So
// what a lock file says about a provider is remembered, and a module that has no lock file yet begins with it.

const lockFile = ".terraform.lock.hcl"

// remembered is how long a version is taken again. After that a new module gets the newest one.
const remembered = 30 * 24 * time.Hour

var lockedProvider = regexp.MustCompile(`(?ms)^provider "([^"]+)" \{.*?^\}`)

// UseKnownProviders gives a module without a lock file one that names the providers this computer has. OpenTofu leaves out
// the ones it does not need. It reports whether it did.
func UseKnownProviders(module, known string) bool {
	path := filepath.Join(module, lockFile)
	if _, err := os.Stat(path); err == nil {
		return false
	}
	entries, _ := os.ReadDir(known)
	var blocks []string
	for _, entry := range entries {
		info, err := entry.Info()
		if err != nil || time.Since(info.ModTime()) > remembered {
			continue
		}
		if body, err := os.ReadFile(filepath.Join(known, entry.Name())); err == nil { //nolint:gosec // the agent's own directory
			blocks = append(blocks, string(body))
		}
	}
	return len(blocks) > 0 && os.WriteFile(path, []byte(strings.Join(blocks, "\n\n")+"\n"), 0o600) == nil
}

// ForgetLock removes a lock file UseKnownProviders has written.
func ForgetLock(module string) { _ = os.Remove(filepath.Join(module, lockFile)) }

// RememberProviders keeps what the module's lock file says about each provider.
func RememberProviders(module, known string) {
	body, err := os.ReadFile(filepath.Join(module, lockFile)) //nolint:gosec // the module's directory was contained to the workspace
	if err != nil || os.MkdirAll(known, 0o700) != nil {
		return
	}
	for _, found := range lockedProvider.FindAllStringSubmatch(strings.ReplaceAll(string(body), "\r\n", "\n"), -1) {
		path := filepath.Join(known, strings.ReplaceAll(found[1], "/", "_")+".hcl")
		if kept, err := os.ReadFile(path); err == nil && string(kept) == found[0] { //nolint:gosec // the agent's own directory
			continue // written once, so that it grows old
		}
		_ = os.WriteFile(path, []byte(found[0]), 0o600)
	}
}
