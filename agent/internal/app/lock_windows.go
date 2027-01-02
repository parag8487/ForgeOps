// SPDX-License-Identifier: Apache-2.0
package app

import (
	"errors"
	"os"

	"golang.org/x/sys/windows"
)

var errLocked = errors.New("agent: the lock is held")

// lockFile is a file that only one process can hold. The system lets go of it when that process ends, however it ends.
type lockFile struct{ file *os.File }

func tryLock(path string) (*lockFile, error) {
	file, err := os.OpenFile(path, os.O_CREATE|os.O_RDWR, 0o600)
	if err != nil {
		return nil, err
	}
	err = windows.LockFileEx(windows.Handle(file.Fd()), windows.LOCKFILE_EXCLUSIVE_LOCK|windows.LOCKFILE_FAIL_IMMEDIATELY, 0, 1, 0,
		&windows.Overlapped{})
	if err != nil {
		_ = file.Close()
		if errors.Is(err, windows.ERROR_LOCK_VIOLATION) || errors.Is(err, windows.ERROR_IO_PENDING) {
			return nil, errLocked
		}
		return nil, err
	}
	return &lockFile{file: file}, nil
}

func (l *lockFile) release() error { return l.file.Close() }
