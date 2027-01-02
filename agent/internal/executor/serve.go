// SPDX-License-Identifier: Apache-2.0
package executor

import (
	"context"
	"encoding/json"
	"fmt"

	"github.com/parag8487/ForgeOps/agent/internal/envelope"
)

// Move is the order to serve another project from now on.
//
// An agent serves one project, because its certificate is for one. So this hands it a new code, as a person would paste one, and
// the agent pairs with it. Nothing of the earlier project goes on working with the new certificate, or the other way round.
type Move struct {
	ProjectID string `json:"project_id"`
	Folder    string `json:"folder"`
	// Code works once, for five minutes, and for this project only.
	Code string `json:"pairing_code"`
}

// Mover pairs this agent with another project. It returns after the new credential is kept, and the session of the old one ends
// a moment later, so that the answer still gets through it.
type Mover interface {
	MoveTo(ctx context.Context, move Move) error
}

// projectServe is not mutating: it changes no file, no container and no cloud, only which project this agent works for. Somebody
// pressed a button for it, and the code, the pairing and the end of the earlier one are in the audit log of the server.
func projectServe(ctx context.Context, d *dispatcher, v *envelope.Verified, sink ProgressSink) (Result, error) {
	if d.mover == nil {
		return Result{}, fmt.Errorf("%w: this agent was not told how to change its project", ErrUnimplemented)
	}
	var move Move
	if err := json.Unmarshal(v.Args(), &move); err != nil {
		return Result{}, fmt.Errorf("%w: %v", ErrBadArgs, err)
	}
	if move.ProjectID == "" || move.Code == "" {
		return Result{}, fmt.Errorf("%w: a project and a code are needed", ErrBadArgs)
	}
	if err := d.mover.MoveTo(ctx, move); err != nil {
		return encoded("failed", map[string]any{"error": err.Error()})
	}
	sink.Progress(100, string(OpProjectServe), "from now on this computer works for the other project")
	return encoded("serving", map[string]any{"project_id": move.ProjectID, "folder": move.Folder})
}
