// SPDX-License-Identifier: Apache-2.0

//go:build !windows

package app

import (
	"errors"
	"os"
	"syscall"
)

var errLocked = errors.New("agent: the lock is held")

// lockFile is a file that only one process can hold. The system lets go of it when that process ends, however it ends.
type lockFile struct{ file *os.File }

func tryLock(path string) (*lockFile, error) {
	file, err := os.OpenFile(path, os.O_CREATE|os.O_RDWR, 0o600)
	if err != nil {
		return nil, err
	}
	if err := syscall.Flock(int(file.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		_ = file.Close()
		if errors.Is(err, syscall.EWOULDBLOCK) {
			return nil, errLocked
		}
		return nil, err
	}
	return &lockFile{file: file}, nil
}

func (l *lockFile) release() error { return l.file.Close() }
