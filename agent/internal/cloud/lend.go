// SPDX-License-Identifier: Apache-2.0

package cloud

import (
	"context"
	"crypto/rand"
	"crypto/subtle"
	"encoding/hex"
	"encoding/json"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"time"

	"github.com/aws/aws-sdk-go-v2/aws"
)

// Lend gives another program on this computer the login, for as long as it runs. The program gets an address to fetch it
// from and not the login itself, because a login from a browser sign-in is good for minutes and a database takes longer
// than that to be made. Every AWS SDK knows this way: containers in AWS get their logins like this.
//
// `directory` belongs to the agent. An empty configuration is put there, or a profile of this computer would win.
func Lend(ctx context.Context, cfg aws.Config, directory string) (env []string, stop func(), err error) {
	if _, err := cfg.Credentials.Retrieve(ctx); err != nil {
		return nil, nil, err
	}
	empty := filepath.Join(directory, "no-aws-profile")
	if err := os.WriteFile(empty, nil, 0o600); err != nil {
		return nil, nil, err
	}
	secret := make([]byte, 24)
	if _, err := rand.Read(secret); err != nil {
		return nil, nil, err
	}
	token := hex.EncodeToString(secret)
	listener, err := (&net.ListenConfig{}).Listen(ctx, "tcp", "127.0.0.1:0")
	if err != nil {
		return nil, nil, err
	}
	server := &http.Server{ReadHeaderTimeout: 10 * time.Second, Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if subtle.ConstantTimeCompare([]byte(r.Header.Get("Authorization")), []byte(token)) != 1 {
			w.WriteHeader(http.StatusForbidden)
			return
		}
		resolved, err := cfg.Credentials.Retrieve(r.Context())
		w.Header().Set("Content-Type", "application/json")
		if err != nil {
			w.WriteHeader(http.StatusInternalServerError)
			_ = json.NewEncoder(w).Encode(map[string]string{"code": "LoginFailed", "message": Explain(err)})
			return
		}
		answer := map[string]string{"AccessKeyId": resolved.AccessKeyID, "SecretAccessKey": resolved.SecretAccessKey, "Token": resolved.SessionToken}
		if resolved.CanExpire {
			answer["Expiration"] = resolved.Expires.UTC().Format(time.RFC3339)
		}
		_ = json.NewEncoder(w).Encode(answer)
	})}
	go func() { _ = server.Serve(listener) }()
	return []string{
		"AWS_CONTAINER_CREDENTIALS_FULL_URI=http://" + listener.Addr().String() + "/", "AWS_CONTAINER_AUTHORIZATION_TOKEN=" + token,
		"AWS_REGION=" + cfg.Region, "AWS_DEFAULT_REGION=" + cfg.Region,
		"AWS_CONFIG_FILE=" + empty, "AWS_SHARED_CREDENTIALS_FILE=" + empty, "AWS_EC2_METADATA_DISABLED=true",
	}, func() { _ = server.Close() }, nil
}
