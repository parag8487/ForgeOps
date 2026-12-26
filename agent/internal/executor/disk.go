// SPDX-License-Identifier: Apache-2.0

package executor

import (
	"fmt"
	"os"
	"runtime"
)

const (
	// tooLittle is what one image and what it is built from easily need. Docker on Windows and on a Mac stops altogether when
	// its disk cannot grow, and takes every other container with it.
	tooLittle = 3 << 30
	// scarce is worth a word before it becomes too little.
	scarce = 8 << 30
)

// dockersDisk is where Docker keeps its images: its own directory on Linux, a file in the user's home elsewhere.
func dockersDisk() string {
	if runtime.GOOS == "linux" {
		if _, err := os.Stat("/var/lib/docker"); err == nil {
			return "/var/lib/docker"
		}
		return "/"
	}
	home, _ := os.UserHomeDir()
	return home
}

// room judges the free space before something is built. `stop` is why it must not begin, and `warn` what is worth saying.
// A disk that cannot be measured is no reason for either.
func room(free uint64, err error) (stop, warn string) {
	gigabytes := float64(free) / (1 << 30)
	switch {
	case err != nil:
	case free < tooLittle:
		stop = fmt.Sprintf("Only %.1f GB are free on the disk where Docker keeps its images. Building needs more, and Docker stops when "+
			"the disk is full, with everything that runs in it. Make room and run it again: `docker system df` shows what Docker "+
			"holds, and `docker builder prune` removes what is left of earlier builds.", gigabytes)
	case free < scarce:
		warn = fmt.Sprintf("only %.1f GB are free on the disk where Docker keeps its images", gigabytes)
	}
	return stop, warn
}

// noRoom looks at the disk, and says why nothing can be built on it. Empty when there is room.
func (x *delivery) noRoom() string {
	stop, warn := room(freeBytes(dockersDisk()))
	if warn != "" {
		x.say(2, "%s", warn)
	}
	return stop
}
