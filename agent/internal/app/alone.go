// SPDX-License-Identifier: Apache-2.0
package app

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"time"
)

// Two agents of one computer share one credential. The server keeps one connection of a device, so they would throw each other
// out for ever. Since an agent can start with the computer, that is easily done: somebody pastes a command while one runs
// where nobody sees it. So an agent holds a lock while it runs, and a command that connects asks the one before to make way.

var (
	errAnotherOne = errors.New("agent: another agent was started on this computer")
	// errRunsAlready is returned to a start that is not needed.
	errRunsAlready = errors.New("agent: an agent runs on this computer already")
)

const (
	lockName  = "agent.lock"
	leaveName = "agent.leave"
	// howLongToWait is enough for an agent that was asked to leave, and looks every second.
	howLongToWait = 10 * time.Second
)

func (a *App) stateFile(name string) (string, error) {
	store, err := a.CredentialStore()
	if err != nil {
		return "", err
	}
	return filepath.Join(store.Dir(), name), nil
}

// beAlone takes the lock. With `instead`, an agent that holds it is asked to leave first.
func (a *App) beAlone(ctx context.Context, instead bool) error {
	if a.alone != nil {
		return nil
	}
	lock, err := a.stateFile(lockName)
	if err != nil {
		return err
	}
	leave, err := a.stateFile(leaveName)
	if err != nil {
		return err
	}
	until := time.Now().Add(howLongToWait)
	for asked := false; ; {
		held, err := tryLock(lock)
		if err == nil {
			_ = os.Remove(leave)
			a.alone = held
			return nil
		}
		if !errors.Is(err, errLocked) {
			return err
		}
		if !instead {
			return errRunsAlready
		}
		if !asked {
			if err := os.WriteFile(leave, nil, 0o600); err != nil {
				return err
			}
			asked = true
		}
		if time.Now().After(until) {
			return errors.New("another ForgeOps agent runs on this computer and does not end. Close its window, then try again")
		}
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(200 * time.Millisecond):
		}
	}
}

// makeWay ends this agent when another one asks for its place.
func (a *App) makeWay(ctx context.Context) error {
	leave, err := a.stateFile(leaveName)
	if err != nil {
		<-ctx.Done()
		return ctx.Err()
	}
	every := time.NewTicker(time.Second)
	defer every.Stop()
	for {
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-every.C:
			if _, err := os.Stat(leave); err == nil {
				return errAnotherOne
			}
		}
	}
}

func (a *App) letGo() error {
	if a.alone == nil {
		return nil
	}
	held := a.alone
	a.alone = nil
	return held.release()
}
