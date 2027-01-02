// SPDX-License-Identifier: Apache-2.0
package session

import (
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"encoding/pem"
	"errors"
	"fmt"
	"strings"
	"time"

	"go.uber.org/zap"

	"github.com/parag8487/ForgeOps/agent/internal/connection"
	"github.com/parag8487/ForgeOps/agent/internal/identity"
)

// ErrExpired means that this computer was away for longer than its certificate lives. Only a new code helps then.
var ErrExpired = errors.New("session: this computer was away for too long, so its certificate ran out. Connect it again with " +
	"the command that ForgeOps shows for the project")

// renewID marks the one heartbeat whose answer is read.
const renewID = "renew-"

// renewal is a key that was made and whose certificate is on its way.
type renewal struct {
	id   string
	pair *identity.KeyPair
	at   time.Time
}

// renewalAnswer is what the server puts into the answer to a heartbeat that carried a request.
type renewalAnswer struct {
	Certificate *struct {
		Rotated    bool   `json:"rotated"`
		Reason     string `json:"reason"`
		ClientCert string `json:"client_cert"`
		CABundle   string `json:"ca_bundle"`
	} `json:"certificate"`
}

func leafOf(certPEM []byte) (*x509.Certificate, error) {
	block, _ := pem.Decode(certPEM)
	if block == nil {
		return nil, errors.New("session: the certificate is not PEM")
	}
	return x509.ParseCertificate(block.Bytes)
}

// renewalDue is true when a quarter of the certificate's life is over. The server says when to renew as well, and a computer
// that is only on for an hour a day would miss such a moment: this way every hour that it is on counts.
func renewalDue(certPEM []byte, now time.Time) bool {
	leaf, err := leafOf(certPEM)
	if err != nil {
		return false
	}
	life := leaf.NotAfter.Sub(leaf.NotBefore)
	return now.After(leaf.NotBefore.Add(life / 4))
}

// askForRenewal adds the request for a new certificate to a heartbeat, when it is time. It returns the id under which the
// answer comes, or nil for an ordinary heartbeat, which nobody answers.
func (s *liveSession) askForRenewal(ctx context.Context, params map[string]any) *string {
	now := s.manager.now()
	s.mu.Lock()
	waiting := s.renewing != nil && now.Sub(s.renewing.at) < 2*time.Minute
	s.mu.Unlock()
	if waiting {
		return nil
	}
	creds, err := s.manager.store.Load(ctx)
	if err != nil || creds.DeviceID != s.creds.DeviceID || !renewalDue(creds.ClientCert, now) {
		return nil
	}
	pair, err := identity.NewKeyPair()
	if err != nil {
		s.manager.logger.Warn("no key for a new certificate", zap.Error(err))
		return nil
	}
	csr, err := identity.BuildCSR(pair, pairingCSRCommonName)
	if err != nil {
		s.manager.logger.Warn("no request for a new certificate", zap.Error(err))
		return nil
	}
	id := fmt.Sprintf("%s%d", renewID, now.UnixNano())
	s.mu.Lock()
	s.renewing = &renewal{id: id, pair: pair, at: now}
	s.mu.Unlock()
	params["csr"] = string(csr)
	return &id
}

// takeRenewal keeps the certificate that came for the key in waiting. Anything else that is no request of the server is not
// for it.
func (s *liveSession) takeRenewal(ctx context.Context, raw []byte) {
	var response connection.Response
	if err := json.Unmarshal(raw, &response); err != nil || response.ID == nil || !strings.HasPrefix(*response.ID, renewID) {
		return
	}
	s.mu.Lock()
	waiting := s.renewing
	if waiting != nil && waiting.id == *response.ID {
		s.renewing = nil
	} else {
		waiting = nil
	}
	s.mu.Unlock()
	if waiting == nil {
		return
	}
	if err := s.keepRenewal(ctx, waiting, response.Result); err != nil {
		s.manager.logger.Warn("the certificate was not renewed; it is tried again", zap.Error(err))
		return
	}
	s.manager.logger.Info("the certificate was renewed")
}

func (s *liveSession) keepRenewal(ctx context.Context, waiting *renewal, result json.RawMessage) error {
	var answer renewalAnswer
	if err := json.Unmarshal(result, &answer); err != nil {
		return err
	}
	got := answer.Certificate
	if got == nil || !got.Rotated {
		if got != nil && got.Reason != "" {
			return errors.New(got.Reason)
		}
		return errors.New("the server sent no certificate")
	}
	// Looked at before anything is replaced: what does not belong to the key would lock this computer out.
	if _, err := tls.X509KeyPair([]byte(got.ClientCert), waiting.pair.KeyPEM); err != nil {
		return err
	}
	creds, err := s.manager.store.Load(ctx)
	if err != nil {
		return err
	}
	if creds.DeviceID != s.creds.DeviceID {
		return errors.New("this computer serves another project by now")
	}
	creds.ClientCert, creds.ClientKey = []byte(got.ClientCert), waiting.pair.KeyPEM
	if got.CABundle != "" {
		creds.CABundle = []byte(got.CABundle)
	}
	return s.manager.store.Save(ctx, creds)
}

// expired says whether a certificate has run out. One that cannot be read is left to the code that uses it.
func expired(certPEM []byte, now time.Time) bool {
	leaf, err := leafOf(certPEM)
	return err == nil && now.After(leaf.NotAfter)
}
