// SPDX-License-Identifier: Apache-2.0

package cloud

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/aws/aws-sdk-go-v2/aws"
	"github.com/aws/aws-sdk-go-v2/credentials"
	"github.com/aws/smithy-go"
)

// played answers AWS's JSON protocol: one function for each operation, by the name in the header.
func played(t *testing.T, region string, answers map[string]func(input map[string]any) any) aws.Config {
	t.Helper()
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, operation, _ := strings.Cut(r.Header.Get("X-Amz-Target"), ".")
		var input map[string]any
		_ = json.NewDecoder(r.Body).Decode(&input)
		answer, known := answers[operation]
		if !known {
			t.Errorf("nobody plays %q (%s %s)", operation, r.Method, r.URL)
			w.WriteHeader(http.StatusNotImplemented)
			return
		}
		w.Header().Set("Content-Type", "application/x-amz-json-1.1")
		_ = json.NewEncoder(w).Encode(answer(input))
	}))
	t.Cleanup(server.Close)
	return aws.Config{Region: region, BaseEndpoint: aws.String(server.URL), Credentials: credentials.NewStaticCredentialsProvider("a", "b", "")}
}

// realPrices serves entries that were copied from AWS's public price list in December 2026: all kinds of one region, and a
// few of two others. It selects from them the way the real service does, so a wrong field or usage name finds nothing.
func realPrices(t *testing.T, region string) *Prices {
	t.Helper()
	raw, err := os.ReadFile("testdata/prices.json")
	if err != nil {
		t.Fatal(err)
	}
	var entries []struct {
		Service string `json:"serviceCode"`
		Product struct {
			Attributes map[string]string `json:"attributes"`
		} `json:"product"`
	}
	var whole []json.RawMessage
	if err := errors.Join(json.Unmarshal(raw, &entries), json.Unmarshal(raw, &whole)); err != nil {
		t.Fatal(err)
	}
	return NewPrices(played(t, region, map[string]func(map[string]any) any{"GetProducts": func(input map[string]any) any {
		found := []string{}
		for at, entry := range entries {
			fits := entry.Service == input["ServiceCode"]
			for _, raw := range input["Filters"].([]any) {
				filter := raw.(map[string]any)
				has, want := entry.Product.Attributes[filter["Field"].(string)], filter["Value"].(string)
				fits = fits && (has == want || filter["Type"] == "CONTAINS" && strings.Contains(has, want))
			}
			if fits {
				found = append(found, string(whole[at]))
			}
		}
		return map[string]any{"PriceList": found, "FormatVersion": "aws_v1"}
	}}))
}

func TestAPriceIsTheOneThatIsBilled(t *testing.T) {
	prices := realPrices(t, "ap-south-1")
	for name, one := range map[string]struct {
		item Price
		want float64
	}{
		"ARM is a price of its own":            {fargate("ARM64", "vCPU-Hours:perCPU"), 0.02383},
		"and so is x86":                        {fargate("X86_64", "vCPU-Hours:perCPU"), 0.04256},
		"an application load balancer":         {loadBalancer("application"), 0.0239},
		"an address in use, not an idle one":   {publicAddress, 0.005},
		"Linux without anything extra on it":   {virtualMachine("t4g.micro"), 0.0056},
		"NAT by the hour, not by the gigabyte": {natGateway, 0.056},
		"a database, not one that stands idle": {database("postgres", "db.t4g.micro", false), 0.021},
		"a cache without extended support":     {cache("redis", "cache.t4g.micro"), 0.02},
		"what is the same in every region":     {Price{Service: "AmazonRoute53", Usage: "HostedZone", Global: true}, 0.5},
		"the key of a region with a long name": {Price{Service: "awskms", Usage: "KMS-Keys"}, 1},
	} {
		got, err := prices.Of(context.Background(), one.item)
		if err != nil || got != one.want {
			t.Errorf("%s: %v, %v; want %v", name, got, err, one.want)
		}
	}
	if _, err := prices.Of(context.Background(), virtualMachine("t99.nano")); !errors.Is(err, ErrNoPrice) {
		t.Errorf("something that does not exist has no price: %v", err)
	}
	for listed, plain := range map[string]string{"BoxUsage:t3.micro": "BoxUsage:t3.micro", "USE1-Fargate-GB-Hours": "Fargate-GB-Hours", "EUC1-NatGateway-Hours": "NatGateway-Hours", "eu-west-1-KMS-Keys": "KMS-Keys", "Multi-AZUsage:db.t3.small": "Multi-AZUsage:db.t3.small"} {
		if got := regionPrefix.ReplaceAllString(listed, ""); got != plain {
			t.Errorf("%s was read as %s", listed, got)
		}
	}
}

func TestAPriceFollowsTheRegionOfTheAccount(t *testing.T) {
	cpu, balancer := fargate("ARM64", "vCPU-Hours:perCPU"), loadBalancer("application")
	seen := map[float64]string{}
	for _, region := range []string{"ap-south-1", "eu-central-1", "us-east-1"} {
		prices := realPrices(t, region)
		first, err := prices.Of(context.Background(), cpu)
		second, err2 := prices.Of(context.Background(), balancer)
		if err != nil || err2 != nil {
			t.Fatalf("%s: %v %v", region, err, err2)
		}
		if other, same := seen[first+second]; same {
			t.Errorf("%s and %s are said to cost the same", region, other)
		}
		seen[first+second] = region
	}
	all, err := realPrices(t, "ap-south-1").ByRegion(context.Background(), cpu)
	if err != nil || len(all) != 3 || all["ap-south-1"] >= all["eu-central-1"] {
		t.Fatalf("to compare regions one question is enough: %v %v", all, err)
	}
}

const shopPlan = `{"planned_values":{"root_module":{"resources":[
 {"address":"aws_ecs_task_definition.web","mode":"managed","type":"aws_ecs_task_definition","name":"web","values":{"cpu":"512","memory":"1024","runtime_platform":[{"cpu_architecture":"ARM64"}]}},
 {"address":"aws_ecs_task_definition.worker","mode":"managed","type":"aws_ecs_task_definition","name":"worker","values":{"cpu":"256","memory":"512","runtime_platform":[]}},
 {"address":"aws_ecs_service.web","mode":"managed","type":"aws_ecs_service","name":"web","values":{"name":"web","desired_count":1,"launch_type":"FARGATE","network_configuration":[{"assign_public_ip":true}]}},
 {"address":"aws_ecs_service.worker","mode":"managed","type":"aws_ecs_service","name":"worker","values":{"name":"worker","desired_count":1,"launch_type":"FARGATE","network_configuration":[{"assign_public_ip":false}]}},
 {"address":"aws_appautoscaling_target.web","mode":"managed","type":"aws_appautoscaling_target","name":"web","values":{"min_capacity":2,"max_capacity":6}},
 {"address":"aws_lb.web","mode":"managed","type":"aws_lb","name":"web","values":{"load_balancer_type":"application","internal":false}},
 {"address":"aws_db_instance.main","mode":"managed","type":"aws_db_instance","name":"main","values":{"engine":"postgres","instance_class":"db.t4g.micro","allocated_storage":20,"storage_type":"gp3","multi_az":true}},
 {"address":"aws_s3_bucket.files","mode":"managed","type":"aws_s3_bucket","name":"files","values":{}},
 {"address":"aws_vpc.main","mode":"managed","type":"aws_vpc","name":"main","values":{}},
 {"address":"aws_iam_role.web","mode":"managed","type":"aws_iam_role","name":"web","values":{}},
 {"address":"data.aws_region.now","mode":"data","type":"aws_region","name":"now","values":{}}],
 "child_modules":[{"address":"module.odd","resources":[{"address":"module.odd.aws_quicksight_user.x","mode":"managed","type":"aws_quicksight_user","name":"x","values":{}}]}]}},
"configuration":{"root_module":{"resources":[
 {"address":"aws_ecs_service.web","expressions":{"task_definition":{"references":["aws_ecs_task_definition.web.arn","aws_ecs_task_definition.web"]}}},
 {"address":"aws_ecs_service.worker","expressions":{"task_definition":{"references":["aws_ecs_task_definition.worker.arn","aws_ecs_task_definition.worker"]}}},
 {"address":"aws_appautoscaling_target.web","expressions":{"resource_id":{"references":["aws_ecs_cluster.main.name","aws_ecs_cluster.main","aws_ecs_service.web.name","aws_ecs_service.web"]}}}]}}}`

func TestAPlanIsPricedFromWhatItMakes(t *testing.T) {
	estimate := EstimatePlan(context.Background(), realPrices(t, "ap-south-1"), []byte(shopPlan))
	if estimate.Problem != "" {
		t.Fatal(estimate.Problem)
	}
	cost := map[string]float64{}
	for _, one := range estimate.Costs {
		cost[one.Address] += one.Dollars
	}
	// Two copies of the web service, because its scaling never goes below that: half a vCPU, a gigabyte and an address each.
	within := func(what string, got, want float64) {
		if got < want-0.02 || got > want+0.02 {
			t.Errorf("%s: %.2f, want %.2f", what, got, want)
		}
	}
	web := 2 * 730 * (0.5*0.02383 + 1*0.00261 + 0.005)
	within("web", cost["aws_ecs_service.web"], web)
	within("worker", cost["aws_ecs_service.worker"], 730*(0.25*0.04256+0.5*0.004655))
	within("the load balancer with its two addresses", cost["aws_lb.web"], 730*(0.0239+2*0.005))
	within("two zones cost twice", cost["aws_db_instance.main"], 730*0.042+20*0.262)
	total := cost["aws_ecs_service.web"] + cost["aws_ecs_service.worker"] + cost["aws_lb.web"] + cost["aws_db_instance.main"]
	within("the month", estimate.Monthly, total)
	within("the month at its largest", estimate.MonthlyMost, total+2*web)
	if len(estimate.ByUse) != 1 || estimate.ByUse[0].Address != "aws_s3_bucket.files" || estimate.ByUse[0].Unit != "GB and month" {
		t.Errorf("what depends on use: %+v", estimate.ByUse)
	}
	if fmt.Sprint(estimate.NotPriced) != "[aws_quicksight_user]" {
		t.Errorf("what it does not know has to be said: %v", estimate.NotPriced)
	}
}

func TestARefusalIsExplainedToSomebodyWhoCanDoSomething(t *testing.T) {
	refused := func(code string) error { return &smithy.GenericAPIError{Code: code, Message: "no"} }
	for want, err := range map[string]error{
		"does not know this access key":    refused("InvalidClientTokenId"),
		"the secret does not belong to it": refused("SignatureDoesNotMatch"),
		"has expired. Sign in again":       refused("ExpiredToken"),
		"is not allowed to do that":        fmt.Errorf("asking: %w", refused("AccessDenied")),
		"aws login":                        errors.New("refresh cached SSO token failed, the SSO session has expired or is invalid"),
		"no AWS login on this computer":    errors.New("failed to refresh cached credentials, no EC2 IMDS role found"),
		"belongs to another AWS account":   fmt.Errorf("%w: 1, and this project is in 2", ErrOtherAccount),
	} {
		if got := Explain(err); !strings.Contains(got, want) {
			t.Errorf("%v was explained as %q", err, got)
		}
	}
}

func TestAnotherAccountIsRefused(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		_, _ = w.Write([]byte(`<GetCallerIdentityResponse xmlns="https://sts.amazonaws.com/doc/2011-06-15/"><GetCallerIdentityResult><Arn>arn:aws:iam::111122223333:root</Arn><UserId>1</UserId><Account>111122223333</Account></GetCallerIdentityResult></GetCallerIdentityResponse>`))
	}))
	defer server.Close()
	t.Setenv("AWS_ENDPOINT_URL", server.URL)
	login := Login{AccessKeyID: "a", SecretAccessKey: "b", Region: "eu-west-1"}
	if _, who, err := login.Open(context.Background()); err != nil || !who.Root || who.Who != "the root user" {
		t.Fatalf("%+v %v", who, err)
	}
	login.Account = "999988887777"
	if _, _, err := login.Open(context.Background()); !errors.Is(err, ErrOtherAccount) {
		t.Fatalf("a login of another account was accepted: %v", err)
	}
}

const serviceState = `{"version":4,"outputs":{"url":{"value":"https://shop.example"},"password":{"value":"x","sensitive":true}},"resources":[
 {"mode":"managed","type":"aws_ecs_service","name":"web","instances":[{"attributes":{"name":"web","cluster":"arn:aws:ecs:x:1:cluster/shop","id":"arn:aws:ecs:x:1:service/shop/web"}}]},
 {"mode":"data","type":"aws_region","name":"now","instances":[{"attributes":{}}]},
 {"module":"module.net","mode":"managed","type":"aws_subnet","name":"public","instances":[{"index_key":0,"attributes":{}},{"index_key":"b","attributes":{}}]}]}`

func TestAStateIsReadTheWayItIsKept(t *testing.T) {
	resources, err := StateResources([]byte(serviceState))
	if err != nil || len(resources) != 3 || resources[1].Address != "module.net.aws_subnet.public[0]" || resources[2].Address != `module.net.aws_subnet.public["b"]` {
		t.Fatalf("%+v %v", resources, err)
	}
	if outputs := StateOutputs([]byte(serviceState)); len(outputs) != 1 || outputs["url"] != "https://shop.example" {
		t.Errorf("a secret output is nobody's business: %v", outputs)
	}
	if _, err := StateResources([]byte(`{"version":5}`)); err == nil {
		t.Error("a format it does not know must not look like an empty environment")
	}
	if key := StateKey("Corner Shop", "Production", "infra/aws"); key != "corner-shop/production/infra-aws/terraform.tfstate" {
		t.Error(key)
	}
}

func service(running, failed int, rollout string) map[string]any {
	return map[string]any{"services": []any{map[string]any{"serviceName": "web", "desiredCount": 1, "runningCount": running, "taskDefinition": "web:3",
		"deployments": []any{map[string]any{"status": "PRIMARY", "rolloutState": rollout, "failedTasks": failed}},
		"events":      []any{map[string]any{"message": "(service web) has started 1 tasks"}}}}}
}

func TestItIsWatchedUntilItIsSteady(t *testing.T) {
	looked := 0
	cfg := played(t, "x", map[string]func(map[string]any) any{"DescribeServices": func(map[string]any) any {
		if looked++; looked == 1 {
			return service(0, 0, "IN_PROGRESS")
		}
		return service(1, 0, "COMPLETED")
	}})
	var said []string
	parts, err := Watch(context.Background(), cfg, []byte(serviceState), time.Minute, func(line string) { said = append(said, line) })
	if err != nil || len(parts) != 1 || parts[0].Healthy == nil || !*parts[0].Healthy || looked != 2 {
		t.Fatalf("%+v %v after %d looks", parts, err, looked)
	}
	if !strings.Contains(said[0], "a new version is being started") || !strings.Contains(said[len(said)-1], "1 of 1 running") {
		t.Errorf("whoever waits has to see it move: %v", said)
	}
}

func TestAContainerThatKeepsStoppingSaysWhy(t *testing.T) {
	cfg := played(t, "x", map[string]func(map[string]any) any{
		"DescribeServices": func(map[string]any) any { return service(0, 3, "IN_PROGRESS") },
		"ListTasks":        func(map[string]any) any { return map[string]any{"taskArns": []string{"arn:aws:ecs:x:1:task/shop/abc"}} },
		"DescribeTasks": func(map[string]any) any {
			return map[string]any{"tasks": []any{map[string]any{"taskArn": "arn:aws:ecs:x:1:task/shop/abc", "stoppedReason": "Essential container in task exited",
				"containers": []any{map[string]any{"name": "web", "exitCode": 1}}}}}
		},
		"DescribeTaskDefinition": func(map[string]any) any {
			return map[string]any{"taskDefinition": map[string]any{"containerDefinitions": []any{map[string]any{"name": "web",
				"logConfiguration": map[string]any{"logDriver": "awslogs", "options": map[string]string{"awslogs-group": "/shop", "awslogs-stream-prefix": "web"}}}}}}
		},
		"GetLogEvents": func(input map[string]any) any {
			if input["logStreamName"] != "web/web/abc" {
				t.Errorf("the wrong log was read: %v", input)
			}
			return map[string]any{"events": []any{map[string]any{"message": "Error: DATABASE_URL is not set"}}}
		},
	})
	parts, err := Watch(context.Background(), cfg, []byte(serviceState), time.Minute, func(string) {})
	if err != nil || parts[0].Healthy == nil || *parts[0].Healthy {
		t.Fatalf("%+v %v", parts, err)
	}
	for _, want := range []string{"Essential container in task exited", "exit code 1", "DATABASE_URL is not set"} {
		if !strings.Contains(parts[0].Evidence, want) {
			t.Errorf("%q is missing from what the engineer gets:\n%s", want, parts[0].Evidence)
		}
	}
}

func TestAFileOfASiteIsKeptAsLongAsItMayBe(t *testing.T) {
	for key, want := range map[string]string{
		"index.html": "max-age=0", "assets/index-BxK3f9aZ.js": "immutable", "_next/static/chunks/main.js": "immutable", "logo.png": "max-age=3600", "sitemap.xml": "max-age=0",
	} {
		if got := cacheControl(key); !strings.Contains(got, want) {
			t.Errorf("%s: %s", key, got)
		}
	}
	if contentType("about") != "text/html; charset=utf-8" || contentType("a/b.JS") != "text/javascript; charset=utf-8" || contentType("x.unknown-thing") != "application/octet-stream" {
		t.Error("a browser would not know what to do with it")
	}
}

func TestAnImageIsNamedByWhatIsInIt(t *testing.T) {
	registry := NewRegistry(aws.Config{Region: "eu-central-1"}, Identity{Account: "123456789012"})
	got := registry.Image("Corner Shop!", "web", "sha256:0123456789abcdef0123456789abcdef")
	if want := "123456789012.dkr.ecr.eu-central-1.amazonaws.com/corner-shop/web:0123456789abcdef"; got != want {
		t.Errorf("%s, want %s", got, want)
	}
}
