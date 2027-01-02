// SPDX-License-Identifier: Apache-2.0
package session

import (
	"testing"
	"time"

	"github.com/parag8487/ForgeOps/agent/internal/identity"
)

func credentialsWithAKey(t *testing.T, device string) Credentials {
	t.Helper()
	pair, err := identity.NewKeyPair()
	if err != nil {
		t.Fatal(err)
	}
	csr, err := identity.BuildCSR(pair, pairingCSRCommonName)
	if err != nil {
		t.Fatal(err)
	}
	creds := syntheticCredentials()
	creds.DeviceID, creds.ClientKey = device, pair.KeyPEM
	creds.ClientCert, _ = newTestCA(t).sign(t, csr, device)
	return creds
}

func TestTwoAgentsOfOneComputerKeepTheirOwnKeys(t *testing.T) {
	ring := newFakeKeyring()
	open := func(dir string) *FileStore {
		t.Helper()
		store, err := newStoreWith(dir, "keychain", ring)
		if err != nil {
			t.Fatal(err)
		}
		return store
	}
	one, two := open(t.TempDir()), open(t.TempDir())
	first, second := credentialsWithAKey(t, "device-1"), credentialsWithAKey(t, "device-2")
	if err := one.Save(t.Context(), first); err != nil {
		t.Fatal(err)
	}
	if _, err := two.Load(t.Context()); err == nil {
		t.Error("the second agent found the key of the first")
	}
	if err := two.Save(t.Context(), second); err != nil {
		t.Fatal(err)
	}
	if kept, err := one.Load(t.Context()); err != nil || kept.DeviceID != "device-1" {
		t.Fatalf("connecting the second agent locked the first out: %q, %v", kept.DeviceID, err)
	}
	if err := two.Wipe(t.Context()); err != nil {
		t.Fatal(err)
	}
	if _, err := one.Load(t.Context()); err != nil {
		t.Errorf("removing the second agent removed the first: %v", err)
	}
}

func TestAnAgentOfAnEarlierVersionFindsItsKey(t *testing.T) {
	ring, dir := newFakeKeyring(), t.TempDir()
	before, err := newStoreWith(dir, "keychain", ring)
	if err != nil {
		t.Fatal(err)
	}
	before.slot = keyringUser // where it was written then
	if err := before.Save(t.Context(), credentialsWithAKey(t, "device-1")); err != nil {
		t.Fatal(err)
	}
	now, err := newStoreWith(dir, "keychain", ring)
	if err != nil {
		t.Fatal(err)
	}
	if kept, err := now.Load(t.Context()); err != nil || kept.DeviceID != "device-1" {
		t.Fatalf("it has to be connected again: %q, %v", kept.DeviceID, err)
	}
	// What another agent wrote there does not open the certificate in this folder.
	before.slot, before.dir = keyringUser, t.TempDir()
	if err := before.Save(t.Context(), credentialsWithAKey(t, "device-2")); err != nil {
		t.Fatal(err)
	}
	if kept, err := now.Load(t.Context()); err == nil {
		t.Errorf("it took the key of %q", kept.DeviceID)
	}
}

func TestReadingAndChangingAtTheSameTime(t *testing.T) {
	store, err := newStoreWith(t.TempDir(), "file", newFakeKeyring())
	if err != nil {
		t.Fatal(err)
	}
	if err := store.Save(t.Context(), syntheticCredentials()); err != nil {
		t.Fatal(err)
	}
	stop, done := time.After(200*time.Millisecond), make(chan struct{})
	go func() {
		defer close(done)
		for n := byte(0); ; n++ {
			select {
			case <-stop:
				return
			default:
				_ = store.Update(t.Context(), func(c *Credentials) error { c.ClientCert, c.ClientKey = []byte{n}, []byte{n}; return nil })
			}
		}
	}()
	for running := true; running; {
		select {
		case <-done:
			running = false
		default:
			if c, err := store.Load(t.Context()); err != nil || len(c.ClientCert) == 1 && string(c.ClientCert) != string(c.ClientKey) {
				t.Fatalf("a certificate beside the key of another one: %v, %v", c, err)
			}
		}
	}
}
