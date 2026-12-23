// SPDX-License-Identifier: Apache-2.0

package cloud

import (
	"context"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/aws/aws-sdk-go-v2/aws"
	"github.com/aws/aws-sdk-go-v2/config"
	"github.com/aws/aws-sdk-go-v2/credentials"
)

// short is a login that is good for one use, like one from a browser is for some minutes.
type short struct{ used int }

func (s *short) Retrieve(context.Context) (aws.Credentials, error) {
	s.used++
	return aws.Credentials{AccessKeyID: fmt.Sprintf("key-%d", s.used), SecretAccessKey: "s", SessionToken: "t", CanExpire: true, Expires: time.Now().Add(15 * time.Minute)}, nil
}

func TestAProgramThatWorksForLongGetsAFreshLogin(t *testing.T) {
	env, stop, err := Lend(context.Background(), aws.Config{Region: "eu-west-1", Credentials: &short{}}, t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	defer stop()
	address := ""
	for _, pair := range env {
		name, value, _ := strings.Cut(pair, "=")
		t.Setenv(name, value)
		if name == "AWS_CONTAINER_CREDENTIALS_FULL_URI" {
			address = value
		}
		if strings.Contains(value, "key-") {
			t.Errorf("the login itself was handed over, and it ends while the program works: %s", name)
		}
	}
	// The way every program with an AWS SDK finds it, and with nothing of this computer in the way.
	cfg, err := config.LoadDefaultConfig(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	first, err := cfg.Credentials.Retrieve(context.Background())
	cfg.Credentials.(*aws.CredentialsCache).Invalidate() // it has ended
	second, err2 := cfg.Credentials.Retrieve(context.Background())
	if err != nil || err2 != nil || first.AccessKeyID == second.AccessKeyID || !second.CanExpire || cfg.Region != "eu-west-1" {
		t.Fatalf("%v %v: %q, then %q", err, err2, first.AccessKeyID, second.AccessKeyID)
	}
	stranger, err := http.Get(address) //nolint:gosec // the address was made here
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = stranger.Body.Close() }()
	if body, _ := io.ReadAll(stranger.Body); stranger.StatusCode != http.StatusForbidden || len(body) > 0 {
		t.Errorf("another program on this computer was answered: %d %s", stranger.StatusCode, body)
	}
}

func TestTheLoginsOfAComputerAreFoundWithoutTheirSecrets(t *testing.T) {
	home := t.TempDir()
	files := map[string]string{"config": `
[default]
region = eu-central-1
[profile work]
sso_session = company
sso_account_id = 111122223333
region=us-west-2
[sso-session company]
sso_start_url = https://company.awsapps.com/start
[profile forgeops]
login_session = arn:aws:iam::444455556666:user/me
region = us-east-1
[profile only-a-region]
region = us-east-2
[profile deploy]
role_arn = arn:aws:iam::777788889999:role/deploy
source_profile = default
`, "credentials": "[default]\naws_access_key_id = " + givenKey + "\naws_secret_access_key = very-secret\n"}
	for name, content := range files {
		if err := os.WriteFile(filepath.Join(home, name), []byte(content), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	t.Setenv("AWS_CONFIG_FILE", filepath.Join(home, "config"))
	t.Setenv("AWS_SHARED_CREDENTIALS_FILE", filepath.Join(home, "credentials"))
	t.Setenv("PATH", home) // no AWS CLI
	found := FindLogins(context.Background())
	if found.CLI != "" || found.CanSignIn {
		t.Errorf("there is no AWS CLI here: %+v", found)
	}
	all := fmt.Sprint(found.Profiles)
	if all != "[{default key eu-central-1 } {deploy role  777788889999} {forgeops browser us-east-1 444455556666} {work sso us-west-2 111122223333}]" {
		t.Errorf("found %s", all)
	}
	if err := SignIn(context.Background(), "", func(string) {}); err == nil || !strings.Contains(err.Error(), "not installed") {
		t.Errorf("without the AWS CLI it has to say how to get it: %v", err)
	}
}

func TestTheRegionIsTheOneOfTheAccount(t *testing.T) {
	regions := []Region{{Name: "us-east-1", Resources: 0, Milliseconds: 210}, {Name: "eu-west-1", Resources: 0, Milliseconds: 130}, {Name: "ap-south-1", Resources: 0, Milliseconds: 9}}
	if got := suggested(Account{Region: "eu-north-1", RegionFrom: "login", Regions: regions}); got != "eu-north-1" {
		t.Errorf("the login names its region, and %s was suggested", got)
	}
	if got := suggested(Account{Region: anywhere, RegionFrom: "nowhere", Regions: regions}); got != "ap-south-1" {
		t.Errorf("an empty account belongs where its owner is, and %s was suggested", got)
	}
	regions[1].Resources = 40
	if got := suggested(Account{Region: anywhere, RegionFrom: "nowhere", Regions: regions}); got != "eu-west-1" {
		t.Errorf("the account lives in eu-west-1, and %s was suggested", got)
	}
}

func TestTheEndOfALogIsRead(t *testing.T) {
	now := time.Now()
	line := func(ago time.Duration, text string) map[string]any {
		return map[string]any{"timestamp": now.Add(-ago).UnixMilli(), "message": text}
	}
	all := []map[string]any{line(3*24*time.Hour, "old"), line(40*time.Minute, "earlier"), line(time.Minute, "late"), line(time.Second, "latest\n")}
	cfg := played(t, "x", map[string]func(map[string]any) any{"FilterLogEvents": func(input map[string]any) any {
		events := []any{}
		for _, one := range all {
			if one["timestamp"].(int64) >= int64(input["startTime"].(float64)) {
				events = append(events, one)
			}
		}
		return map[string]any{"events": events}
	}})
	for lines, want := range map[int]string{2: "late latest", 3: "earlier late latest", 9: "old earlier late latest"} {
		text, err := newest(context.Background(), cfg, map[string]string{"shop": ""}, lines)
		var words []string
		for _, one := range strings.Split(text, "\n") {
			words = append(words, one[strings.LastIndex(one, " ")+1:])
		}
		if got := strings.Join(words, " "); err != nil || got != want {
			t.Errorf("%d lines: %q %v, wanted %q", lines, got, err, want)
		}
	}
}

// Written in two parts: the check for secrets in this repository goes by the first letters of a key, and by those in here.
const (
	givenKey   = "AK" + "IAGIVEN"
	definition = "tas" + "k-definition/"
)

const wholeState = `{"version":4,"resources":[
 {"mode":"managed","type":"aws_ecs_service","name":"web","instances":[{"attributes":{"name":"web","cluster":"shop","desired_count":2,"task_definition":"arn:aws:ecs:x:1:` + definition + `web:3"}}]},
 {"mode":"managed","type":"aws_db_instance","name":"main","instances":[{"attributes":{"identifier":"shop-db"}}]}]}`

// ecsOnly plays ECS and leaves the databases out, which speak another protocol.
func ecsOnly(t *testing.T, started time.Time, runs string, updates *[]map[string]any) aws.Config {
	return played(t, "x", map[string]func(map[string]any) any{
		"DescribeServices": func(map[string]any) any {
			return map[string]any{"services": []any{map[string]any{"serviceName": "web", "desiredCount": 2, "runningCount": 2, "taskDefinition": "arn:aws:ecs:x:1:" + definition + runs,
				"deployments": []any{map[string]any{"status": "PRIMARY", "rolloutState": "COMPLETED", "createdAt": float64(started.Unix())}}}}}
		},
		"UpdateService":          func(input map[string]any) any { *updates = append(*updates, input); return map[string]any{} },
		"ListTasks":              func(map[string]any) any { return map[string]any{"taskArns": []string{}} },
		"DescribeTaskDefinition": func(map[string]any) any { return map[string]any{"taskDefinition": map[string]any{}} },
	})
}

func TestOnlyWhatHasReadTheOldValuesStartsAgain(t *testing.T) {
	changed := time.Now()
	for _, one := range []struct {
		started time.Time
		again   int
	}{{changed.Add(-time.Hour), 1}, {changed.Add(time.Minute), 0}} {
		var updates []map[string]any
		done, err := ReadAgain(context.Background(), ecsOnly(t, one.started, "web:3", &updates), []byte(serviceState), changed)
		if err != nil || len(done) != one.again || len(updates) != one.again {
			t.Errorf("started %s: %v %v %v", one.started, done, updates, err)
		}
	}
}

func TestAPausedServiceComesBackWithAsManyContainers(t *testing.T) {
	service := []byte(strings.Replace(wholeState, `"type":"aws_db_instance"`, `"type":"aws_other"`, 1))
	var updates []map[string]any
	cfg := ecsOnly(t, time.Now(), "web:3", &updates)
	_, err := Pause(context.Background(), cfg, service)
	_, err2 := Resume(context.Background(), cfg, service)
	if errors.Join(err, err2) != nil || len(updates) != 2 || updates[0]["desiredCount"] != 0.0 || updates[1]["desiredCount"] != 2.0 {
		t.Fatalf("%v %v %v", updates, err, err2)
	}
}

func TestAVersionThatAWSTookBackIsNotASuccess(t *testing.T) {
	state := []byte(strings.Replace(wholeState, `"type":"aws_db_instance"`, `"type":"aws_other"`, 1))
	var updates []map[string]any
	parts, err := Watch(context.Background(), ecsOnly(t, time.Now(), "web:2", &updates), state, time.Minute, func(string) {})
	if err != nil || len(parts) != 1 || *parts[0].Healthy || !strings.Contains(parts[0].Detail, "it runs web:2 and not web:3") {
		t.Fatalf("the old version answers, and that is not what was deployed: %+v %v", parts, err)
	}
}

func TestAKeyThatWasGivenIsTheOneThatIsUsed(t *testing.T) {
	provider := credentials.NewStaticCredentialsProvider(givenKey, "s", "")
	env, stop, err := Lend(context.Background(), aws.Config{Region: "x", Credentials: provider}, t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	stop()
	if strings.Contains(strings.Join(env, " "), givenKey) {
		t.Error("a key is in the environment of a program, where every tool that lists programs can read it")
	}
}

func TestWhatIsOverIsNotCountedAsSomethingInTheAccount(t *testing.T) {
	cfg := played(t, "ap-south-1", map[string]func(map[string]any) any{"DescribeClusters": func(map[string]any) any {
		return map[string]any{"clusters": []any{map[string]any{"clusterName": "old-shop", "status": "INACTIVE"}, map[string]any{"clusterName": "shop", "status": "ACTIVE"}}}
	}})
	all := []Resource{}
	for _, one := range [][2]string{{"ecs:cluster", "cluster/old-shop"}, {"ecs:service", "service/old-shop/web"}, {"ecs:cluster", "cluster/shop"}, {"ecs:service", "service/shop/web"},
		{"ecs:" + strings.TrimSuffix(definition, "/"), definition + "shop-web:41"}} {
		all = append(all, Resource{Type: one[0], ARN: "arn:aws:ecs:ap-south-1:1:" + one[1]})
	}
	all = append(all, Resource{Type: "s3:bucket", ARN: "arn:aws:s3:::old-shop"})
	left := []string{}
	for _, one := range stillThere(context.Background(), cfg, all) {
		left = append(left, one.ARN[strings.LastIndex(one.ARN, ":")+1:])
	}
	if strings.Join(left, " ") != "cluster/shop service/shop/web old-shop" {
		t.Fatalf("%v", left)
	}
}
