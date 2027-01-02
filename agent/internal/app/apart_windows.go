// SPDX-License-Identifier: Apache-2.0
package app

import (
	"os/exec"
	"syscall"

	"golang.org/x/sys/windows"
)

// apart lets a process live on without this one and without a window.
func apart(cmd *exec.Cmd) {
	cmd.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CreationFlags: windows.CREATE_NO_WINDOW | windows.CREATE_NEW_PROCESS_GROUP}
}
