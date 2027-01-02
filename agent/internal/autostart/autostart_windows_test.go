// SPDX-License-Identifier: Apache-2.0
package autostart

import (
	"testing"

	"golang.org/x/sys/windows/registry"
)

func TestItIsTurnedOnAndOff(t *testing.T) {
	// A key of its own: a test must not change what starts with somebody's computer.
	where = `Software\ForgeOps-test\Run`
	t.Cleanup(func() {
		_ = registry.DeleteKey(registry.CURRENT_USER, where)
		_ = registry.DeleteKey(registry.CURRENT_USER, `Software\ForgeOps-test`)
	})
	if said, err := Command(); err != nil || said != "" {
		t.Fatalf("before: %q, %v", said, err)
	}
	if err := Off(); err != nil {
		t.Fatalf("turning off what is off: %v", err)
	}
	if err := On(`C:\Program Files\x\forgeops-agent.exe`); err != nil {
		t.Fatal(err)
	}
	if said, _ := Command(); said != `"C:\Program Files\x\forgeops-agent.exe" run --background` {
		t.Errorf("started is %s", said)
	}
	if err := Off(); err != nil {
		t.Fatal(err)
	}
	if said, _ := Command(); said != "" {
		t.Errorf("after: %q", said)
	}
}
