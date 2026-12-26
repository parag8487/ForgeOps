// SPDX-License-Identifier: Apache-2.0

//go:build !windows

package executor

import "golang.org/x/sys/unix"

func freeBytes(path string) (uint64, error) {
	var disk unix.Statfs_t
	if err := unix.Statfs(path, &disk); err != nil {
		return 0, err
	}
	return disk.Bavail * uint64(disk.Bsize), nil //nolint:gosec,unconvert // its type differs between the systems, and it is never negative
}
