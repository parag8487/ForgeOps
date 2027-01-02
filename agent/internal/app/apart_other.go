// SPDX-License-Identifier: Apache-2.0

//go:build !windows

package app

import (
	"os/exec"
	"syscall"
)

// apart lets a process live on without this one.
func apart(cmd *exec.Cmd) { cmd.SysProcAttr = &syscall.SysProcAttr{Setsid: true} }
