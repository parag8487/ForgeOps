// SPDX-License-Identifier: Apache-2.0

// Package cloud is what the agent does in the user's AWS account besides running OpenTofu there: finding out whose account
// it is, what things cost, giving it images, values and files, and looking at what runs.
package cloud

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"strings"
	"time"

	"github.com/aws/aws-sdk-go-v2/aws"
	"github.com/aws/aws-sdk-go-v2/config"
	"github.com/aws/aws-sdk-go-v2/credentials"
	"github.com/aws/aws-sdk-go-v2/credentials/stscreds"
	"github.com/aws/aws-sdk-go-v2/service/sts"
	"github.com/aws/smithy-go"
)

// Login says how to reach the account. Without a key it is the login that is already on this computer, so that nothing has
// to be stored anywhere.
type Login struct {
	Profile         string `json:"profile"`
	RoleARN         string `json:"role_arn"`
	ExternalID      string `json:"external_id"`
	AccessKeyID     string `json:"access_key_id"`
	SecretAccessKey string `json:"secret_access_key"`
	SessionToken    string `json:"session_token"`
	// Region is where to work. Empty means the one the login itself names.
	Region string `json:"region"`
	// Account is the one that is meant. Any other is refused, because a second profile is easily picked by mistake.
	Account string `json:"account"`
	// StateBucket keeps what OpenTofu knows about the resources it made, for every region. StateRegion is where it is.
	StateBucket string `json:"state_bucket"`
	StateRegion string `json:"state_region"`
}

// ErrOtherAccount refuses to work in an account that is not the one that was agreed on.
var ErrOtherAccount = errors.New("cloud: this login belongs to another AWS account")

// anywhere is where questions are asked that have the same answer in every region, when nobody named one yet.
const anywhere = "us-east-1"

// Open resolves the login and makes sure that AWS accepts it. The region has to be known.
func (l Login) Open(ctx context.Context) (aws.Config, Identity, error) {
	cfg, who, from, err := l.Meet(ctx)
	if err == nil && from == "nowhere" {
		err = errors.New("no AWS region is set, neither here nor in this login. Choose one where you connected the account")
	}
	return cfg, who, err
}

// Meet is Open for getting to know an account, whose region may still have to be chosen. `from` says where it came from.
func (l Login) Meet(ctx context.Context) (cfg aws.Config, who Identity, from string, err error) {
	options := []func(*config.LoadOptions) error{
		config.WithHTTPClient(&http.Client{Timeout: 60 * time.Second}),
		config.WithAppID("forgeops-agent"),
		// A login that is about to end is renewed before it is used once more.
		config.WithCredentialsCacheOptions(func(o *aws.CredentialsCacheOptions) { o.ExpiryWindow = 2 * time.Minute }),
	}
	if l.Region != "" {
		options = append(options, config.WithRegion(l.Region))
	}
	if l.AccessKeyID != "" {
		options = append(options, config.WithCredentialsProvider(
			credentials.NewStaticCredentialsProvider(l.AccessKeyID, l.SecretAccessKey, l.SessionToken)))
	} else if l.Profile != "" {
		options = append(options, config.WithSharedConfigProfile(l.Profile))
	}
	if cfg, err = config.LoadDefaultConfig(ctx, options...); err != nil {
		return aws.Config{}, Identity{}, "", err
	}
	switch {
	case l.Region != "":
		from = "chosen"
	case cfg.Region != "" && l.Profile != OwnProfile: // signing in there needed one, and nobody was asked which
		from = "login"
	default:
		cfg.Region, from = nonEmpty(cfg.Region, anywhere), "nowhere"
	}
	if l.RoleARN != "" {
		cfg.Credentials = aws.NewCredentialsCache(stscreds.NewAssumeRoleProvider(sts.NewFromConfig(cfg), l.RoleARN,
			func(o *stscreds.AssumeRoleOptions) {
				o.RoleSessionName = "forgeops"
				if l.ExternalID != "" {
					o.ExternalID = aws.String(l.ExternalID)
				}
			}))
	}
	if who, err = identify(ctx, cfg); err != nil {
		return aws.Config{}, Identity{}, "", err
	}
	if l.Account != "" && who.Account != l.Account {
		return aws.Config{}, Identity{}, "", fmt.Errorf("%w: %s, and this project is in %s", ErrOtherAccount, who.Account, l.Account)
	}
	return cfg, who, from, nil
}

// Identity is who AWS says is calling.
type Identity struct {
	Account string `json:"account"`
	ARN     string `json:"arn"`
	// Who is that in words: the root user, a user or a role by name.
	Who  string `json:"who"`
	Root bool   `json:"root"`
}

func identify(ctx context.Context, cfg aws.Config) (Identity, error) {
	answer, err := sts.NewFromConfig(cfg).GetCallerIdentity(ctx, &sts.GetCallerIdentityInput{})
	if err != nil {
		return Identity{}, err
	}
	who := Identity{Account: aws.ToString(answer.Account), ARN: aws.ToString(answer.Arn)}
	_, resource, _ := cutLast(who.ARN, ":")
	switch parts := strings.Split(resource, "/"); {
	case resource == "root":
		who.Root, who.Who = true, "the root user"
	case parts[0] == "user":
		who.Who = "the user " + parts[len(parts)-1]
	case parts[0] == "assumed-role" && len(parts) > 1:
		who.Who = "the role " + parts[1]
	default:
		who.Who = resource
	}
	return who, nil
}

func cutLast(text, separator string) (before, after string, found bool) {
	if at := strings.LastIndex(text, separator); at >= 0 {
		return text[:at], text[at+len(separator):], true
	}
	return "", text, false
}

// Explain says what a refusal of AWS means for the person who has to do something about it.
func Explain(err error) string {
	if err == nil {
		return ""
	}
	if errors.Is(err, ErrOtherAccount) {
		return strings.TrimPrefix(err.Error(), "cloud: ") + "."
	}
	text := err.Error()
	switch {
	case strings.Contains(text, "failed to get shared config profile"):
		return "There is no AWS profile of that name on this computer. `aws configure list-profiles` shows the ones there are."
	case strings.Contains(strings.ToLower(text), "sso") && (strings.Contains(text, "expired") || strings.Contains(text, "invalid") || strings.Contains(text, "refresh")):
		return "Your AWS sign-in on this computer has expired. Run `aws login` (or `aws sso login`, if your company uses it) and try again."
	case strings.Contains(text, "no EC2 IMDS role found"), strings.Contains(text, "failed to refresh cached credentials"), strings.Contains(text, "static credentials are empty"):
		return "There is no AWS login on this computer. Run `aws login` there, which signs in with your browser, or give ForgeOps an access key."
	}
	var refused smithy.APIError
	if errors.As(err, &refused) {
		switch code := refused.ErrorCode(); {
		case code == "InvalidClientTokenId" || code == "UnrecognizedClientException" || code == "InvalidAccessKeyId":
			return "AWS does not know this access key. It may have been deleted, or belong to another partition."
		case code == "SignatureDoesNotMatch":
			return "AWS knows this access key, but the secret does not belong to it."
		case code == "ExpiredToken" || code == "ExpiredTokenException" || code == "RequestExpired":
			return "This AWS login has expired. Sign in again."
		case code == "AuthFailure":
			return "AWS accepts this login, and its service EC2 does not. That is usual in a new account until AWS has activated it, which can take a day. " +
				"Networks, virtual machines, containers and databases have to wait for that. A website or a function outside a network does not."
		case code == "OptInRequired" || code == "SubscriptionRequiredException":
			return "This AWS account is not activated for that yet. AWS says: " + refused.ErrorMessage()
		case Denied(err):
			return "This AWS login is not allowed to do that. AWS says: " + refused.ErrorMessage()
		}
		return refused.ErrorCode() + ": " + refused.ErrorMessage()
	}
	return text
}

// Denied reports whether AWS refused for want of a permission.
func Denied(err error) bool {
	var refused smithy.APIError
	if !errors.As(err, &refused) {
		return false
	}
	switch refused.ErrorCode() {
	case "AccessDenied", "AccessDeniedException", "UnauthorizedOperation", "AuthorizationError", "AuthorizationErrorException", "Forbidden", "403":
		return true
	}
	return false
}

func has(err error, codes ...string) bool {
	var refused smithy.APIError
	if !errors.As(err, &refused) {
		return false
	}
	for _, code := range codes {
		if refused.ErrorCode() == code {
			return true
		}
	}
	return false
}
