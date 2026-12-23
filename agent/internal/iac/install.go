// SPDX-License-Identifier: Apache-2.0

package iac

import (
	"archive/zip"
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"runtime"
	"time"
)

// Version is the OpenTofu the agent installs when a computer has none, and tests against.
const Version = "1.12.5"

// checksums are those of the official release archives. Whatever else arrives under that name is not installed.
var checksums = map[string]string{
	"darwin_amd64":  "45ab896c37c9e2b461604d3fd162867e825bef85b2c2c4c5443b28dc5fb51bd4",
	"darwin_arm64":  "dbb5a5bae9b0cabf622cd81a80ea02230eae8a3813215400df41a2cb89b47157",
	"linux_amd64":   "dade9650e6b74fc7a8b986bd8717497d32f9e09cf82e479afef4977fa3085536",
	"linux_arm64":   "528f4eea63452bbddb30fa4f1780b57fac8d7676f9dda0f772e847bb62c1260a",
	"windows_amd64": "465adc4bdf4aa80c650387b7ada2cf750f7908bf1fae7f35b05402c384e79928",
}

const maxArchive = 200 << 20

// OwnBinary is where an OpenTofu of the agent's own would be.
func OwnBinary(stateDir string) string {
	name := "tofu"
	if runtime.GOOS == "windows" {
		name += ".exe"
	}
	return filepath.Join(stateDir, "tools", "tofu-"+Version, name)
}

// Install fetches the official release, checks that it is the one this agent knows, and puts it where only the agent uses
// it. Nothing is changed on the computer besides that folder.
func Install(ctx context.Context, stateDir string, say func(string)) (string, error) {
	return install(ctx, stateDir, "https://github.com/opentofu/opentofu/releases/download", checksums[runtime.GOOS+"_"+runtime.GOARCH], say)
}

func install(ctx context.Context, stateDir, from, checksum string, say func(string)) (string, error) {
	target := OwnBinary(stateDir)
	if _, err := os.Stat(target); err == nil {
		return target, nil
	}
	if checksum == "" {
		return "", fmt.Errorf("there is no OpenTofu release for %s on %s. Install it from https://opentofu.org/docs/intro/install/", runtime.GOOS, runtime.GOARCH)
	}
	address := fmt.Sprintf("%s/v%s/tofu_%s_%s_%s.zip", from, Version, Version, runtime.GOOS, runtime.GOARCH)
	say("fetching " + address)
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, address, nil)
	if err != nil {
		return "", err
	}
	response, err := (&http.Client{Timeout: 10 * time.Minute}).Do(request)
	if err != nil {
		return "", fmt.Errorf("OpenTofu could not be fetched: %w", err)
	}
	defer func() { _ = response.Body.Close() }()
	if response.StatusCode != http.StatusOK {
		return "", fmt.Errorf("OpenTofu could not be fetched: %s answered %s", address, response.Status)
	}
	archive, err := io.ReadAll(io.LimitReader(response.Body, maxArchive))
	if err != nil {
		return "", fmt.Errorf("OpenTofu could not be fetched: %w", err)
	}
	if sum := sha256.Sum256(archive); hex.EncodeToString(sum[:]) != checksum {
		return "", errors.New("what arrived is not the OpenTofu release it should be, so it was not installed")
	}
	say("the checksum is right")
	files, err := zip.NewReader(bytes.NewReader(archive), int64(len(archive)))
	if err != nil {
		return "", err
	}
	for _, file := range files.File {
		if file.Name != filepath.Base(target) {
			continue
		}
		if err := os.MkdirAll(filepath.Dir(target), 0o700); err != nil {
			return "", err
		}
		content, err := file.Open()
		if err != nil {
			return "", err
		}
		defer func() { _ = content.Close() }()
		// Under another name first, so that a half-written program is never found under the right one.
		part, err := os.OpenFile(target+".part", os.O_CREATE|os.O_TRUNC|os.O_WRONLY, 0o700) //nolint:gosec // a program has to be executable
		if err != nil {
			return "", err
		}
		_, copyErr := io.Copy(part, io.LimitReader(content, 4*maxArchive))
		if err := errors.Join(copyErr, part.Close()); err != nil {
			return "", err
		}
		return target, os.Rename(target+".part", target)
	}
	return "", fmt.Errorf("the archive has no %s in it", filepath.Base(target))
}
