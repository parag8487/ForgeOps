// SPDX-License-Identifier: Apache-2.0

//go:build !windows

package autostart

import (
	"errors"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
)

// searchPath is where programs are found. What the system starts by itself has a short one, in which Docker is often missing.
func searchPath() string {
	path := os.Getenv("PATH")
	for _, more := range []string{"/usr/local/bin", "/opt/homebrew/bin", "/usr/bin", "/bin"} {
		if !strings.Contains(":"+path+":", ":"+more+":") {
			path = strings.Trim(path+":"+more, ":")
		}
	}
	return path
}

func escaped(text string) string {
	return strings.NewReplacer("&", "&amp;", "<", "&lt;", ">", "&gt;").Replace(text)
}

// On starts `program` whenever this user signs in.
func On(program string) error {
	path, err := unit()
	if err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil { //nolint:gosec // G301: where the system reads it
		return err
	}
	if err := os.WriteFile(path, []byte(content(program)), 0o644); err != nil { //nolint:gosec // G306: it holds no secret
		return err
	}
	if err := enable(); err != nil {
		_ = os.Remove(path)
		return err
	}
	return nil
}

// Off ends that. It is no error when it was not on.
func Off() error {
	path, err := unit()
	if err != nil {
		return err
	}
	if _, err := os.Stat(path); errors.Is(err, fs.ErrNotExist) {
		return nil
	}
	_ = disable()
	return os.Remove(path)
}

// Command is where it is written what starts, or nothing.
func Command() (string, error) {
	path, err := unit()
	if err != nil {
		return "", err
	}
	if _, err := os.Stat(path); errors.Is(err, fs.ErrNotExist) {
		return "", nil
	}
	return path, err
}
