// SPDX-License-Identifier: Apache-2.0
package autostart

import (
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
)

const service = "forgeops-agent.service"

// unit is a service of this user. It needs no root.
func unit() (string, error) {
	base, err := os.UserConfigDir()
	return filepath.Join(base, "systemd", "user", service), err
}

func content(program string) string {
	return `[Unit]
Description=ForgeOps agent
After=network-online.target

[Service]
ExecStart="` + program + `" run
Environment="PATH=` + searchPath() + `"
Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
`
}

func systemctl(args ...string) error {
	said, err := exec.Command("systemctl", append([]string{"--user"}, args...)...).CombinedOutput() //nolint:gosec // G204: fixed words
	if errors.Is(err, exec.ErrNotFound) {
		return errors.New("this Linux has no systemd, so the agent cannot start by itself. Start it with `forgeops-agent run --background`")
	}
	if err != nil {
		return fmt.Errorf("systemd refused it: %s", strings.TrimSpace(string(said)))
	}
	return nil
}

func enable() error  { return systemctl("enable", service) }
func disable() error { return systemctl("disable", service) }
