// SPDX-License-Identifier: Apache-2.0
package app

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"sync/atomic"
	"time"

	"go.uber.org/zap"

	"github.com/parag8487/ForgeOps/agent/internal/executor"
	"github.com/parag8487/ForgeOps/agent/internal/session"
	"github.com/parag8487/ForgeOps/agent/internal/workspace"
)

// answerGetsThrough is how long the session of the earlier project stays open after the agent was handed over, because the
// answer "done" goes through it.
const answerGetsThrough = 1500 * time.Millisecond

// heldStore is the credential store as one session sees it. A session that ends because its agent was handed over must not wipe
// what the next one needs: the server revokes the earlier certificate at the same moment, and a revoked session wipes.
type heldStore struct {
	session.Store
	released atomic.Bool
}

func (s *heldStore) Wipe(ctx context.Context) error {
	if s.released.Load() {
		return nil
	}
	return s.Store.Wipe(ctx)
}

// freshStore keeps the credential of a pairing until it is complete, so that a code that does not work costs nothing.
type freshStore struct {
	session.Store
	got  session.Credentials
	have bool
}

func (s *freshStore) Save(_ context.Context, c session.Credentials) error {
	s.got, s.have = c, true
	return nil
}

func (s *freshStore) Load(context.Context) (session.Credentials, error) {
	if !s.have {
		return session.Credentials{}, session.ErrNoCredentials
	}
	return s.got, nil
}

func (s *freshStore) Wipe(context.Context) error {
	s.got, s.have = session.Credentials{}, false
	return nil
}

// mover implements executor.Mover for the session that runs.
type mover struct {
	app   *App
	store session.Store
	held  *heldStore
}

// MoveTo pairs this agent with another project. The server asks, and this computer decides: about the folder, and about whether
// it wants to be asked at all. The code is exchanged at the server it is paired with already, and at no other.
func (m *mover) MoveTo(ctx context.Context, move executor.Move) error {
	if m.app.cfg.Session.StayWithProject {
		return errors.New("this computer is set to stay with its project (AGENT_STAY_WITH_PROJECT). Connect it with a command instead")
	}
	folder := strings.TrimSpace(move.Folder)
	if why := workspace.Led(folder); why != "" {
		return errors.New(why)
	}
	before, err := m.store.Load(ctx)
	if err != nil {
		return fmt.Errorf("the present connection cannot be read: %w", err)
	}
	fresh := &freshStore{Store: m.store}
	manager, err := session.NewManager(m.app.cfg.BackendWSSURL, session.Deps{
		Store: fresh, Logger: m.app.logger.Named("session"), AgentVersion: m.app.bi.Version,
	})
	if err != nil {
		return err
	}
	// Where the codes are exchanged is where this agent was paired. It is kept with the credential since this version.
	result, err := manager.Pair(ctx, move.Code, firstOf(before.BackendURL, m.app.cfg.BackendWSSURL))
	if err != nil {
		return err
	}
	if result.ProjectID != move.ProjectID {
		return errors.New("the code belongs to another project, so nothing was changed")
	}
	next := fresh.got
	next.WorkspaceRoot, next.BackendURL = folder, firstOf(before.BackendURL, m.app.cfg.BackendWSSURL)
	m.held.released.Store(true)
	if err := m.store.Save(ctx, next); err != nil {
		m.held.released.Store(false)
		return fmt.Errorf("the new connection could not be kept: %w", err)
	}
	m.app.UseWorkspaceRoot(folder)
	m.app.logger.Info("this agent serves another project from now on", zap.String("project_id", move.ProjectID), zap.String("workspace", folder))
	// This session and no other. The server ends it as well, most of the time sooner, and then the next one runs already.
	time.AfterFunc(answerGetsThrough, m.app.thisSession())
	return nil
}

func firstOf(values ...string) string {
	for _, value := range values {
		if strings.TrimSpace(value) != "" {
			return value
		}
	}
	return ""
}

// hold gives a session its own view of the store, which it loses when the agent is handed over.
func (a *App) hold(store session.Store) *heldStore {
	a.sessionStore = &heldStore{Store: store}
	return a.sessionStore
}

// rememberBackend takes the server from the credential when nothing else names one, which is how an agent runs that was not
// started inside a folder of ForgeOps.
func (a *App) rememberBackend(store session.Store) {
	if strings.TrimSpace(a.cfg.BackendWSSURL) != "" {
		return
	}
	creds, err := store.Load(context.Background())
	if err != nil {
		return
	}
	a.cfg.BackendWSSURL = firstOf(creds.BackendURL, creds.SessionWSURL)
}

// thisSession gives what ends the session that runs now, and neither the agent nor a later session.
func (a *App) thisSession() func() {
	a.sessionMu.Lock()
	defer a.sessionMu.Unlock()
	if a.sessionEnd == nil {
		return func() {}
	}
	return a.sessionEnd
}

// serveSessions runs one session after the other. There is a next one only when the agent was handed over to another project.
func (a *App) serveSessions(ctx context.Context) error {
	for {
		sctx, cancel := context.WithCancel(ctx)
		a.sessionMu.Lock()
		a.sessionEnd = cancel
		a.sessionMu.Unlock()
		err := a.serveSession(sctx)
		cancel()
		if ctx.Err() != nil || a.sessionStore == nil || !a.sessionStore.released.Load() {
			return err
		}
		a.ResetSession()
	}
}
