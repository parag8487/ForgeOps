// SPDX-License-Identifier: Apache-2.0

package iac

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

const lockedTwo = `# This file is maintained automatically by "tofu init".

provider "registry.opentofu.org/hashicorp/aws" {
  version     = "6.75.0"
  constraints = "~> 6.0"
  hashes = [
    "h1:abc=",
  ]
}

provider "registry.opentofu.org/hashicorp/random" {
  version = "3.7.2"
}
`

func TestAProviderIsFetchedOnceForAllProjects(t *testing.T) {
	first, second, known := t.TempDir(), t.TempDir(), filepath.Join(t.TempDir(), "locks")
	if UseKnownProviders(first, known) {
		t.Fatal("nothing is known yet")
	}
	if err := os.WriteFile(filepath.Join(first, lockFile), []byte(lockedTwo), 0o600); err != nil {
		t.Fatal(err)
	}
	RememberProviders(first, known)
	if UseKnownProviders(first, known) {
		t.Fatal("a module's own lock file is the user's, and was replaced")
	}
	if !UseKnownProviders(second, known) {
		t.Fatal("the next project fetches everything again")
	}
	body, _ := os.ReadFile(filepath.Join(second, lockFile))
	if text := string(body); !strings.Contains(text, `"h1:abc="`) || strings.Count(text, "provider ") != 2 {
		t.Fatalf("the second module begins with\n%s", text)
	}
	ForgetLock(second)
	old := time.Now().Add(-remembered - time.Hour)
	entries, _ := os.ReadDir(known)
	for _, entry := range entries {
		if err := os.Chtimes(filepath.Join(known, entry.Name()), old, old); err != nil {
			t.Fatal(err)
		}
	}
	if UseKnownProviders(second, known) {
		t.Fatal("a new project gets a provider of last year for ever")
	}
}
