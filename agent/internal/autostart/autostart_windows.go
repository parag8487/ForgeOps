// SPDX-License-Identifier: Apache-2.0
package autostart

import (
	"errors"

	"golang.org/x/sys/windows/registry"
)

// command is what runs at the start: this program, without a window.
func command(program string) string { return `"` + program + `" run --background` }

// where is the list of this user's own programs that start with Windows. It needs no administrator, and it is in Settings,
// where everybody can turn it off.
var where = `Software\Microsoft\Windows\CurrentVersion\Run`

// On starts `program` with Windows from now on.
func On(program string) error {
	key, _, err := registry.CreateKey(registry.CURRENT_USER, where, registry.SET_VALUE)
	if err != nil {
		return err
	}
	defer func() { _ = key.Close() }()
	return key.SetStringValue(Name, command(program))
}

// Off ends that. It is no error when it was not on.
func Off() error {
	key, err := registry.OpenKey(registry.CURRENT_USER, where, registry.SET_VALUE)
	if errors.Is(err, registry.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	defer func() { _ = key.Close() }()
	if err := key.DeleteValue(Name); err != nil && !errors.Is(err, registry.ErrNotExist) {
		return err
	}
	return nil
}

// Command is what is started, or nothing.
func Command() (string, error) {
	key, err := registry.OpenKey(registry.CURRENT_USER, where, registry.QUERY_VALUE)
	if errors.Is(err, registry.ErrNotExist) {
		return "", nil
	}
	if err != nil {
		return "", err
	}
	defer func() { _ = key.Close() }()
	said, _, err := key.GetStringValue(Name)
	if errors.Is(err, registry.ErrNotExist) {
		return "", nil
	}
	return said, err
}
