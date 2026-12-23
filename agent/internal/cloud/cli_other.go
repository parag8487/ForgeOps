// SPDX-License-Identifier: Apache-2.0

//go:build !windows

package cloud

import "runtime"

// HowToGetTheCLI is the shortest way on this system.
func HowToGetTheCLI() string {
	if runtime.GOOS == "darwin" {
		return "Run `brew install awscli`, and start the agent again."
	}
	return "Install it as https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html says, and start the agent again."
}
