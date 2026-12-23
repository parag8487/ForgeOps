// SPDX-License-Identifier: Apache-2.0
package app

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"sync"

	"github.com/parag8487/ForgeOps/agent/internal/policy"
	"github.com/parag8487/ForgeOps/agent/internal/session"
)

// heldRules is the agent's second opinion on every command: ForgeOps' own rules, as this agent got them when it was paired or
// when it last connected. It satisfies executor.PolicySource.
//
// The envelope has shown that both sides hold the same rules. This asks them what they say.
type heldRules struct {
	load      func(context.Context) (session.Credentials, error)
	evaluator *policy.Evaluator

	mu     sync.Mutex
	digest string
}

func newHeldRules(store session.Store) *heldRules {
	return &heldRules{load: store.Load, evaluator: policy.NewEvaluator()}
}

func (h *heldRules) BundleDigest() string {
	h.mu.Lock()
	defer h.mu.Unlock()
	return h.digest
}

// Evaluate asks the rules the envelope names. A newer bundle is adopted when the agent connects, and is read here with the
// first command that names it.
func (h *heldRules) Evaluate(ctx context.Context, input map[string]any, digest string) (map[string]any, error) {
	if err := h.have(ctx, digest); err != nil {
		return nil, err
	}
	return h.evaluator.Evaluate(ctx, input, strings.TrimPrefix(digest, "sha256:"))
}

func (h *heldRules) have(ctx context.Context, digest string) error {
	h.mu.Lock()
	defer h.mu.Unlock()
	if digest != "" && h.digest == digest {
		return nil
	}
	held, err := h.load(ctx)
	if err != nil {
		return fmt.Errorf("agent: reading the rules this agent holds: %w", err)
	}
	if len(held.PolicyBundle) == 0 {
		return errors.New("agent: this agent holds no rules; pair it again to receive them")
	}
	if held.PolicyBundleDigest != digest {
		return fmt.Errorf("agent: the command names the rules %s and this agent holds %s", digest, held.PolicyBundleDigest)
	}
	if err := h.evaluator.Load(ctx, held.PolicyBundle); err != nil {
		return fmt.Errorf("agent: the rules this agent holds cannot be read: %w", err)
	}
	h.digest = digest
	return nil
}
