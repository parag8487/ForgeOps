// SPDX-License-Identifier: Apache-2.0

package executor

import (
	"encoding/base64"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
)

// dockerSignedIn makes a configuration for one `docker push` that is signed in to one registry, and returns how to throw
// it away. `docker login` would keep the password on this computer after the push, and on Windows the store it uses
// refuses passwords as long as AWS makes them.
func dockerSignedIn(host, user, password string) (directory string, forget func(), err error) {
	forget = func() {}
	if directory, err = os.MkdirTemp("", "forgeops-docker-"); err != nil {
		return "", forget, err
	}
	forget = func() { _ = os.RemoveAll(directory) }
	usual := os.Getenv("DOCKER_CONFIG")
	if usual == "" {
		if home, err := os.UserHomeDir(); err == nil {
			usual = filepath.Join(home, ".docker")
		}
	}
	// Where Docker itself is found is a part of the usual configuration, and has to stay the same.
	var known struct {
		CurrentContext string `json:"currentContext,omitempty"`
	}
	if body, err := os.ReadFile(filepath.Join(usual, "config.json")); err == nil { //nolint:gosec // Docker's own configuration
		_ = json.Unmarshal(body, &known)
	}
	if contexts := filepath.Join(usual, "contexts"); known.CurrentContext != "" {
		if err := os.CopyFS(filepath.Join(directory, "contexts"), os.DirFS(contexts)); err != nil && !errors.Is(err, os.ErrNotExist) {
			known.CurrentContext = ""
		}
	}
	body, err := json.Marshal(map[string]any{"currentContext": known.CurrentContext, "auths": map[string]any{
		host: map[string]string{"auth": base64.StdEncoding.EncodeToString([]byte(user + ":" + password))}}})
	if err != nil {
		return directory, forget, err
	}
	return directory, forget, os.WriteFile(filepath.Join(directory, "config.json"), body, 0o600)
}
