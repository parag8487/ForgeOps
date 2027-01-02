// SPDX-License-Identifier: Apache-2.0
package app

import (
	"fmt"
	"os"
	"os/exec"

	"github.com/spf13/cobra"

	"github.com/parag8487/ForgeOps/agent/internal/autostart"
)

const (
	logName = "agent.log"
	// logLimit is where the log of an agent without a window begins anew.
	logLimit = 5 << 20
)

// runApart starts this program once more, without a window, and comes back. Its words go into a file.
func (a *App) runApart(args ...string) (string, error) {
	program, err := os.Executable()
	if err != nil {
		return "", err
	}
	path, err := a.stateFile(logName)
	if err != nil {
		return "", err
	}
	how := os.O_CREATE | os.O_WRONLY | os.O_APPEND
	if info, err := os.Stat(path); err == nil && info.Size() > logLimit {
		how = os.O_CREATE | os.O_WRONLY | os.O_TRUNC
	}
	log, err := os.OpenFile(path, how, 0o600)
	if err != nil {
		return "", err
	}
	defer func() { _ = log.Close() }()
	cmd := exec.Command(program, args...) //nolint:gosec // G204: this program itself
	cmd.Stdout, cmd.Stderr = log, log
	apart(cmd)
	if err := cmd.Start(); err != nil {
		return "", err
	}
	return path, cmd.Process.Release()
}

func newAutostartCmd() *cobra.Command {
	cmd := &cobra.Command{
		Use:       "autostart on|off|status",
		Short:     "Start the agent when you sign in to this computer",
		ValidArgs: []string{"on", "off", "status"},
		Args:      cobra.MatchAll(cobra.ExactArgs(1), cobra.OnlyValidArgs),
		RunE: func(cmd *cobra.Command, args []string) error {
			switch args[0] {
			case "on":
				if err := startWithComputer(); err != nil {
					return err
				}
			case "off":
				if err := autostart.Off(); err != nil {
					return err
				}
			}
			said, err := autostart.Command()
			if err != nil {
				return err
			}
			if said == "" {
				_, _ = fmt.Fprintln(cmd.OutOrStdout(), "The agent does not start by itself.")
				return nil
			}
			_, _ = fmt.Fprintf(cmd.OutOrStdout(), "The agent starts when you sign in to this computer, without a window.\n"+
				"  %s\nTurn it off with `forgeops-agent autostart off`. On Windows, Settings, Apps, Startup does the same.\n", said)
			return nil
		},
	}
	return cmd
}

func startWithComputer() error {
	program, err := os.Executable()
	if err != nil {
		return err
	}
	return autostart.On(program)
}
