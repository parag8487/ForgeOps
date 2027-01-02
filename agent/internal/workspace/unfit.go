// SPDX-License-Identifier: Apache-2.0

// Package workspace decides which folders an agent serves when ForgeOps, and not a person at this computer, names one.
package workspace

import (
	"path"
	"path/filepath"
	"regexp"
	"strings"
)

var (
	drive  = regexp.MustCompile(`^[A-Za-z]:`)
	slashs = regexp.MustCompile(`[\\/]+`)

	ofWindows = set("windows", "program files", "program files (x86)", "programdata", "recovery", "perflogs",
		"system volume information", "$recycle.bin")
	ofUnix = set("bin", "boot", "dev", "etc", "lib", "lib64", "proc", "run", "sbin", "sys", "usr")
	ofKeys = set(".ssh", ".aws", ".azure", ".gnupg", ".kube", ".docker", ".password-store")
)

func set(names ...string) map[string]bool {
	out := make(map[string]bool, len(names))
	for _, name := range names {
		out[name] = true
	}
	return out
}

// Unfit says why a folder cannot be a project, or nothing when it can. It is the same rule as `unfit` in the server's
// `core/folders.py`, and it is here as well because the server only asks: what is done on this computer is decided on it.
func Unfit(folder string) string {
	said := strings.TrimSpace(folder)
	if said == "" {
		return "No folder was named."
	}
	onWindows := drive.MatchString(said)
	whole := slashs.ReplaceAllString(said, "/")
	if onWindows {
		whole = path.Clean("/" + whole[2:])
	} else {
		if !strings.HasPrefix(whole, "/") {
			return said + " is not a whole path."
		}
		whole = path.Clean(whole)
	}
	var parts []string
	for _, part := range strings.Split(strings.ToLower(whole), "/") {
		if part != "" {
			parts = append(parts, part)
		}
	}
	for at, part := range parts {
		if ofKeys[part] {
			return said + " is where keys and sign-ins are kept, so it cannot be a project."
		}
		if onWindows && part == "appdata" && !(len(parts) > at+2 && parts[at+1] == "local" && parts[at+2] == "temp") {
			return said + " is where programs keep their own files, so it cannot be a project."
		}
	}
	switch {
	case len(parts) == 0:
		return said + " is a whole disk. Choose the folder of one project."
	case onWindows && ofWindows[parts[0]], !onWindows && ofUnix[parts[0]]:
		return said + " belongs to the system of this computer, so it cannot be a project."
	case len(parts) <= 2 && (parts[0] == "users" || parts[0] == "home"), len(parts) == 1 && parts[0] == "root":
		return said + " holds everything of a person, not one project. Choose the folder of the project in it."
	}
	return ""
}

// Led says why a folder cannot be a project after every link on the way to it was followed. A folder that is not there yet is
// judged by its name alone: a project from GitHub is copied into it later.
func Led(folder string) string {
	if why := Unfit(folder); why != "" {
		return why
	}
	if real, err := filepath.EvalSymlinks(folder); err == nil {
		return Unfit(real)
	}
	return ""
}
