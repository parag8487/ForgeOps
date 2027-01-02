// SPDX-License-Identifier: Apache-2.0
package autostart

import (
	"os"
	"path/filepath"
	"strings"
)

// unit is a launch agent. macOS reads the folder when somebody signs in, so nothing has to be loaded now.
func unit() (string, error) {
	home, err := os.UserHomeDir()
	return filepath.Join(home, "Library", "LaunchAgents", "dev.forgeops.agent.plist"), err
}

func escaped(text string) string {
	return strings.NewReplacer("&", "&amp;", "<", "&lt;", ">", "&gt;").Replace(text)
}

func content(program string) string {
	return `<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>Label</key><string>dev.forgeops.agent</string>
	<key>ProgramArguments</key><array><string>` + escaped(program) + `</string><string>run</string></array>
	<key>EnvironmentVariables</key><dict><key>PATH</key><string>` + escaped(searchPath()) + `</string></dict>
	<key>RunAtLoad</key><true/>
	<key>ProcessType</key><string>Background</string>
</dict>
</plist>
`
}

func enable() error  { return nil }
func disable() error { return nil }
