// SPDX-License-Identifier: Apache-2.0

package cloud

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/aws/aws-sdk-go-v2/aws"
	"github.com/aws/aws-sdk-go-v2/credentials"
	"github.com/aws/aws-sdk-go-v2/service/ec2"
)

// spoken plays an account in every language AWS speaks. An operation is named by its header, by the `Action` of a form, or
// by method and path. What it answers with is JSON or XML; "403 Code" and the like are a refusal. It keeps every call.
type spoken struct {
	mu      sync.Mutex
	answers map[string]string
	calls   []string
	bodies  map[string][]string
}

func account(t *testing.T, region string, answers map[string]string) (aws.Config, *spoken) {
	t.Helper()
	s := &spoken{answers: answers, bodies: map[string][]string{}}
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		body, _ := io.ReadAll(r.Body)
		_, operation, named := strings.Cut(r.Header.Get("X-Amz-Target"), ".")
		if form, err := url.ParseQuery(string(body)); !named && err == nil && form.Get("Action") != "" {
			operation, named = form.Get("Action"), true
		}
		if !named {
			operation = r.Method + " " + r.URL.Path
			for key := range r.URL.Query() {
				if known := operation + "?" + key; answers[known] != "" {
					operation = known
				}
			}
		}
		s.mu.Lock()
		s.calls = append(s.calls, operation)
		s.bodies[operation] = append(s.bodies[operation], string(body))
		s.mu.Unlock()
		answer, known := answers[operation]
		if !known {
			t.Errorf("nobody plays %q", operation)
			w.WriteHeader(http.StatusNotImplemented)
			return
		}
		if status, code, _ := strings.Cut(answer, " "); len(status) == 3 {
			number, _ := strconv.Atoi(status)
			w.Header().Set("X-Amzn-Errortype", code)
			w.WriteHeader(number)
			switch {
			case r.Method == http.MethodHead:
			case r.Header.Get("X-Amz-Target") != "":
				_, _ = io.WriteString(w, `{"__type": "`+code+`"}`)
			default:
				_, _ = io.WriteString(w, "<ErrorResponse><Error><Code>"+code+"</Code><Message>no</Message></Error><Code>"+code+"</Code></ErrorResponse>")
			}
			return
		}
		w.Header().Set("Content-Type", "text/xml")
		if strings.HasPrefix(answer, "{") {
			w.Header().Set("Content-Type", "application/x-amz-json-1.1")
		}
		_, _ = io.WriteString(w, answer)
	}))
	t.Cleanup(server.Close)
	return aws.Config{Region: region, BaseEndpoint: aws.String(server.URL), Credentials: credentials.NewStaticCredentialsProvider("a", "b", ""),
		RetryMaxAttempts: 1}, s
}

func (s *spoken) sent(operation string) []string {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.bodies[operation]
}

func TestTheWholeAccountIsLookedAt(t *testing.T) {
	t.Setenv("AWS_ENDPOINT_URL", "http://127.0.0.1:1") // nobody measures how far away a stand-in is
	answers := map[string]string{
		"GET /2013-04-01/hostedzone": `<ListHostedZonesResponse><HostedZones><HostedZone><Id>/hostedzone/1</Id><Name>shop.example.</Name></HostedZone>` +
			`<HostedZone><Id>/hostedzone/2</Id><Name>inside.example.</Name><Config><PrivateZone>true</PrivateZone></Config></HostedZone></HostedZones></ListHostedZonesResponse>`,
		"DescribeVpcs":        `<DescribeVpcsResponse><vpcSet><item><vpcId>vpc-1</vpcId></item></vpcSet></DescribeVpcsResponse>`,
		"DescribeRegions":     `<DescribeRegionsResponse><regionInfo><item><regionName>eu-central-1</regionName></item><item><regionName>ap-south-1</regionName></item></regionInfo></DescribeRegionsResponse>`,
		"ListClusters":        `{"clusterArns": ["arn:aws:ecs:eu-central-1:1:cluster/shop"]}`,
		"DescribeClusters":    `{"clusters": [{"clusterName": "shop", "status": "ACTIVE"}]}`,
		"DescribeDBInstances": `403 AccessDenied`,
		"HEAD /forgeops-state-123456789012-eu-central-1": `404 NotFound`,
		"GetProducts": `{"PriceList": []}`,
		"SimulatePrincipalPolicy": `<SimulatePrincipalPolicyResponse><SimulatePrincipalPolicyResult><EvaluationResults>` +
			`<member><EvalActionName>iam:CreateRole</EvalActionName><EvalDecision>implicitDeny</EvalDecision></member>` +
			`<member><EvalActionName>ecs:CreateCluster</EvalActionName><EvalDecision>allowed</EvalDecision></member>` +
			`</EvaluationResults></SimulatePrincipalPolicyResult></SimulatePrincipalPolicyResponse>`,
		"POST /ListResources": `{"Resources": [{"Arn": "arn:aws:s3:::assets", "ResourceType": "s3:bucket", "Region": "eu-central-1",
			"Properties": [{"Name": "tags", "Data": [{"Key": "Name", "Value": "Pictures"}, {"Key": "forgeops-project", "Value": "shop"}]}]}]}`,
		"POST /GetIndex": `{"State": "ACTIVE"}`,
		"GetParameter":   `{"Parameter": {"Value": "Europe (Frankfurt)"}}`,
	}
	cfg, asked := account(t, "eu-central-1", answers)
	who := Identity{Account: "123456789012", ARN: "arn:aws:sts::123456789012:assumed-role/deployer/sam"}
	found := Look(context.Background(), cfg, who, "login")
	if !slices.Equal(found.Domains, []string{"shop.example"}) || found.DefaultVPC != "vpc-1" || !slices.Equal(found.Clusters, []string{"shop"}) {
		t.Errorf("found %v %v %v", found.Domains, found.DefaultVPC, found.Clusters)
	}
	if !slices.Equal(found.NotAllowed, []string{"databases"}) || !slices.Equal(found.MayNot, []string{"iam:CreateRole"}) {
		t.Errorf("what it may not do: %v, %v", found.NotAllowed, found.MayNot)
	}
	if found.StateReady || found.StateBucket != "forgeops-state-123456789012-eu-central-1" || !found.ResourcesComplete {
		t.Errorf("state %v %q, complete %v", found.StateReady, found.StateBucket, found.ResourcesComplete)
	}
	if len(found.Resources) != 1 || found.Resources[0].Name != "Pictures" || found.Resources[0].Project != "shop" {
		t.Errorf("one bucket that two regions name is one bucket: %+v", found.Resources)
	}
	if len(found.Regions) != 2 || found.Regions[0].Place != "Europe (Frankfurt)" || found.Suggested == "" {
		t.Errorf("regions %+v, suggested %q", found.Regions, found.Suggested)
	}
	if role, _ := url.ParseQuery(asked.sent("SimulatePrincipalPolicy")[0]); role.Get("PolicySourceArn") != "arn:aws:iam::123456789012:role/deployer" {
		t.Errorf("a session has no permissions of its own, its role has: %s", role.Get("PolicySourceArn"))
	}
}

// A company may allow its accounts one region only. Asked without a region, AWS then answers that everything is refused.
func TestWhatIsRefusedIsAskedForTheRegionItWillHappenIn(t *testing.T) {
	cfg, asked := account(t, "ap-southeast-2", map[string]string{"SimulatePrincipalPolicy": `<SimulatePrincipalPolicyResponse><SimulatePrincipalPolicyResult>` +
		`</SimulatePrincipalPolicyResult></SimulatePrincipalPolicyResponse>`})
	if _, err := mayNot(context.Background(), cfg, Identity{Account: "1", ARN: "arn:aws:sts::1:assumed-role/deployer/sam"}); err != nil {
		t.Fatal(err)
	}
	where := map[string]string{}
	for _, body := range asked.sent("SimulatePrincipalPolicy") {
		form, _ := url.ParseQuery(body)
		if form.Get("ContextEntries.member.1.ContextKeyName") != "aws:RequestedRegion" {
			t.Errorf("the region is not said: %s", body)
		}
		for key, value := range form {
			if strings.HasPrefix(key, "ActionNames.") {
				where[value[0]] = form.Get("ContextEntries.member.1.ContextKeyValues.member.1")
			}
		}
	}
	if len(where) != len(needed) || where["s3:CreateBucket"] != "ap-southeast-2" || where["rds:CreateDBInstance"] != "ap-southeast-2" {
		t.Errorf("asked for %v", where)
	}
	if where["iam:CreateRole"] != "us-east-1" || where["cloudfront:CreateDistribution"] != "us-east-1" {
		t.Errorf("roles and CloudFront belong to no region, and AWS counts them as us-east-1: %v", where)
	}
}

// EC2 has to be activated for an account, and until then answers that the login is wrong, which every other service accepts.
func TestAServiceThatIsNotActivatedIsSaidAndTheRegionStays(t *testing.T) {
	t.Setenv("AWS_ENDPOINT_URL", "http://127.0.0.1:1")
	answers := map[string]string{
		"GET /2013-04-01/hostedzone": `<ListHostedZonesResponse><HostedZones></HostedZones></ListHostedZonesResponse>`,
		"DescribeVpcs":               `401 AuthFailure`, "DescribeRegions": `401 AuthFailure`, "ListClusters": `{"clusterArns": []}`,
		"DescribeDBInstances":                   `<DescribeDBInstancesResponse><DescribeDBInstancesResult></DescribeDBInstancesResult></DescribeDBInstancesResponse>`,
		"HEAD /forgeops-state-1-ap-southeast-2": `404 NotFound`, "GetProducts": `{"PriceList": []}`,
		"SimulatePrincipalPolicy": `<SimulatePrincipalPolicyResponse><SimulatePrincipalPolicyResult></SimulatePrincipalPolicyResult></SimulatePrincipalPolicyResponse>`,
		"POST /ListResources":     `{"Resources": [{"Arn": "arn:aws:s3:::assets", "ResourceType": "s3:bucket", "Region": "ap-southeast-2"}]}`,
		"POST /GetIndex":          `{"State": "ACTIVE"}`, "GetParameter": `{"Parameter": {"Value": "Asia Pacific (Sydney)"}}`,
	}
	who := Identity{Account: "1", ARN: "arn:aws:sts::1:assumed-role/deployer/sam"}
	cfg, _ := account(t, "ap-southeast-2", answers)
	found := Look(context.Background(), cfg, who, "login")
	if !slices.Contains(found.NotAllowed, "networks") || !slices.Contains(found.NotAllowed, "the list of regions") {
		t.Errorf("nobody is told: %v", found.NotAllowed)
	}
	if len(found.Regions) != 1 || found.Regions[0].Name != "ap-southeast-2" || len(found.Resources) != 1 {
		t.Errorf("the region of the login is known without the list: %+v, %+v", found.Regions, found.Resources)
	}
	if !slices.Contains(found.MayNot, "ec2:CreateSecurityGroup") {
		t.Errorf("nothing can be made in EC2 until it is activated: %v", found.MayNot)
	}
	if found = Look(context.Background(), cfg, who, "nowhere"); len(found.Regions) != 0 {
		t.Errorf("a region nobody chose is not one to offer: %+v", found.Regions)
	}
	_, err := ec2.NewFromConfig(cfg).DescribeVpcs(context.Background(), &ec2.DescribeVpcsInput{})
	if said := Explain(err); !strings.Contains(said, "EC2") || !strings.Contains(said, "activat") {
		t.Errorf("said %q", said)
	}
}

// AWS publishes its price lists for everybody, so a login that may not ask for prices still gets to know them.
func TestALoginThatMayNotAskForPricesReadsThePublicList(t *testing.T) {
	const lists = "GET /offers/v1.0/aws/"
	cfg, asked := account(t, "ap-southeast-2", map[string]string{
		"GetProducts": `400 AccessDeniedException`,
		lists + "AmazonRDS/current/ap-southeast-2/index.json": `{"products": {
			"A": {"attributes": {"usagetype": "APS2-InstanceUsage:db.t4g.micro", "databaseEngine": "MySQL", "regionCode": "ap-southeast-2"}},
			"B": {"attributes": {"usagetype": "APS2-InstanceUsage:db.t4g.micro", "databaseEngine": "PostgreSQL", "regionCode": "ap-southeast-2"}}},
			"terms": {"OnDemand": {"A": {"A.1": {"priceDimensions": {"A.1.1": {"beginRange": "0", "pricePerUnit": {"USD": "9"}}}}},
				"B": {"B.1": {"priceDimensions": {"B.1.1": {"beginRange": "0", "pricePerUnit": {"USD": "0.025"}}}}}},
				"Reserved": {"B": {"B.2": {"priceDimensions": {"B.2.1": {"beginRange": "0", "pricePerUnit": {"USD": "0.01"}}}}}}}}`,
		lists + "AmazonRoute53/current/index.json": `{"products": {"Z": {"attributes": {"usagetype": "HostedZone"}}},
			"terms": {"OnDemand": {"Z": {"Z.1": {"priceDimensions": {"Z.1.1": {"beginRange": "0", "pricePerUnit": {"USD": "0.5"}}}}}}}}`,
		lists + "AWSLambda/current/ap-southeast-2/index.json": `404 NotFound`,
	})
	ctx, prices := context.Background(), NewPrices(cfg)
	for range 2 {
		if amount, err := prices.Of(ctx, database("postgres", "db.t4g.micro", false)); err != nil || amount != 0.025 {
			t.Fatalf("PostgreSQL costs %v, %v", amount, err)
		}
	}
	if _, err := prices.Of(ctx, database("postgres", "db.m7g.large", false)); !errors.Is(err, ErrNoPrice) {
		t.Errorf("the list has no such entry: %v", err)
	}
	if amount, err := prices.Of(ctx, Price{Service: "AmazonRoute53", Usage: "HostedZone", Global: true}); err != nil || amount != 0.5 {
		t.Errorf("a zone costs %v, %v", amount, err)
	}
	if _, err := prices.Of(ctx, Price{Service: "AWSLambda", Usage: "Lambda-GB-Second-ARM"}); !Denied(err) {
		t.Errorf("without the list it stays what it was, a refusal: %v", err)
	}
	// The list of virtual machines has hundreds of megabytes. Nobody waits for that, and what is missing is said.
	if _, err := prices.Of(ctx, natGateway); !errors.Is(err, ErrNoPrice) {
		t.Errorf("a NAT gateway: %v", err)
	}
	if everywhere, err := prices.ByRegion(ctx, fargate("ARM64", "GB-Hours")); err != nil || len(everywhere) != 0 {
		t.Errorf("regions are not compared then: %v, %v", everywhere, err)
	}
	if read := len(asked.sent(lists + "AmazonRDS/current/ap-southeast-2/index.json")); read != 1 {
		t.Errorf("a list of many megabytes was fetched %d times", read)
	}
}

func TestTheBucketForTheStateIsPrivateAndKeepsOldVersions(t *testing.T) {
	const at = "/forgeops-state-1-ap-south-1"
	ok := "<ok/>"
	cfg, asked := account(t, "ap-south-1", map[string]string{"PUT " + at: ok, "PUT " + at + "?publicAccessBlock": ok, "PUT " + at + "?versioning": ok,
		"PUT " + at + "?policy": ok, "PUT " + at + "?lifecycle": ok})
	name, err := PrepareState(context.Background(), cfg, Identity{Account: "1", ARN: "arn:aws-cn:iam::1:user/sam"})
	if err != nil || name != "forgeops-state-1-ap-south-1" {
		t.Fatal(name, err)
	}
	for operation, says := range map[string]string{"": "ap-south-1", "?publicAccessBlock": "<RestrictPublicBuckets>true", "?versioning": "Enabled",
		"?policy": `arn:aws-cn:s3:::forgeops-state-1-ap-south-1/*`, "?lifecycle": "<NoncurrentDays>90"} {
		if got := asked.sent("PUT " + at + operation); len(got) != 1 || !strings.Contains(got[0], says) {
			t.Errorf("%q was sent as %v", operation, got)
		}
	}
	cfg, _ = account(t, "us-east-1", map[string]string{"PUT /forgeops-state-1-us-east-1": "403 AccessDenied"})
	if _, err := PrepareState(context.Background(), cfg, Identity{Account: "1"}); !Denied(err) {
		t.Errorf("a refusal has to be told: %v", err)
	}
}

func TestOnlyAValueThatChangedIsWrittenAndNoneIsLeftBehind(t *testing.T) {
	path := ValuesPath("Corner Shop", "Production")
	cfg, asked := account(t, "x", map[string]string{"PutParameter": `{"Version": 2}`, "DeleteParameters": `{}`,
		"GetParametersByPath": `{"Parameters": [{"Name": "` + path + `/SAME", "Value": "a"}, {"Name": "` + path + `/OTHER", "Value": "old"}]}`})
	values := map[string]string{"SAME": "a", "OTHER": "new", "FRESH": "b"}
	for _, write := range []bool{false, true} {
		changed, err := KeepValues(context.Background(), cfg, path, values, write)
		if err != nil || !slices.Equal(changed, []string{"FRESH", "OTHER"}) {
			t.Fatal(changed, err)
		}
	}
	written := asked.sent("PutParameter")
	if len(written) != 2 || !strings.Contains(written[0], `/forgeops/corner-shop/production/FRESH`) || !strings.Contains(written[1], "SecureString") {
		t.Errorf("written: %v", written)
	}
	if err := ForgetValues(context.Background(), cfg, path); err != nil || !strings.Contains(asked.sent("DeleteParameters")[0], path+"/OTHER") {
		t.Errorf("forgotten: %v %v", asked.sent("DeleteParameters"), err)
	}
	blind, writes := account(t, "x", map[string]string{"GetParametersByPath": "400 AccessDeniedException", "PutParameter": `{}`})
	if changed, err := KeepValues(context.Background(), blind, path, values, true); err != nil || len(changed) != 3 || len(writes.sent("PutParameter")) != 3 {
		t.Errorf("who may write and not read writes all of them: %v %v", changed, err)
	}
}

func TestARegistryIsMadeOnceAndAnImageIsSentOnce(t *testing.T) {
	ctx, who := context.Background(), Identity{Account: "123456789012"}
	cfg, asked := account(t, "eu-west-1", map[string]string{"DescribeRepositories": "400 RepositoryNotFoundException", "CreateRepository": `{}`, "PutLifecyclePolicy": `{}`,
		"GetAuthorizationToken": `{"authorizationData": [{"authorizationToken": "` + base64.StdEncoding.EncodeToString([]byte("AWS:once")) + `"}]}`})
	registry := NewRegistry(cfg, who)
	image := registry.Image("Corner Shop", "web", "sha256:0123456789abcdef0123")
	if image != "123456789012.dkr.ecr.eu-west-1.amazonaws.com/corner-shop/web:0123456789abcdef" {
		t.Fatal(image)
	}
	if there, err := registry.Prepare(ctx, image, map[string]string{ProjectTag: "p"}); there || err != nil {
		t.Fatal(there, err)
	}
	if made := asked.sent("CreateRepository"); len(made) != 1 || !strings.Contains(made[0], `"corner-shop/web"`) || !strings.Contains(made[0], `"scanOnPush":true`) {
		t.Errorf("made %v", made)
	}
	if user, password, err := registry.Password(ctx); user != "AWS" || password != "once" || err != nil {
		t.Error(user, err)
	}

	cfg, asked = account(t, "eu-west-1", map[string]string{"DescribeImages": `{"imageDetails": [{}]}`, "DeleteRepository": `{}`,
		"DescribeRepositories": `{"repositories": [{"repositoryName": "corner-shop/web"}, {"repositoryName": "corner-shop-two/web"}]}`})
	registry = NewRegistry(cfg, who)
	if there, err := registry.Prepare(ctx, image, nil); !there || err != nil {
		t.Errorf("it is there already: %v", err)
	}
	if gone, err := registry.Remove(ctx, "Corner Shop"); err != nil || !slices.Equal(gone, []string{"corner-shop/web"}) || len(asked.sent("DeleteRepository")) != 1 {
		t.Errorf("only its own are removed: %v %v", gone, err)
	}
	cfg, _ = account(t, "eu-west-1", map[string]string{"DescribeImages": "400 ImageNotFoundException"})
	if there, err := NewRegistry(cfg, who).Has(ctx, image); there || err != nil {
		t.Error(there, err)
	}
}

func TestTheBillIsTheProjectsOwn(t *testing.T) {
	cfg, asked := account(t, "ap-south-1", map[string]string{"GetCostAndUsage": `{"ResultsByTime": [{"TimePeriod": {"Start": "2026-12-01", "End": "2026-12-27"}, "Groups": [
		{"Keys": ["Amazon ECS"], "Metrics": {"UnblendedCost": {"Amount": "3.10", "Unit": "USD"}}},
		{"Keys": ["Amazon RDS"], "Metrics": {"UnblendedCost": {"Amount": "9.405", "Unit": "USD"}}},
		{"Keys": ["Tax"], "Metrics": {"UnblendedCost": {"Amount": "0", "Unit": "USD"}}}]}]}`})
	bill, err := Costs(context.Background(), cfg, "p-1", "production")
	if err != nil || len(bill.Months) != 1 || bill.Waiting != "" {
		t.Fatalf("%+v %v", bill, err)
	}
	if month := bill.Months[0]; len(month.Services) != 2 || month.Services[0].Name != "Amazon RDS" || month.Dollars < 12.5 || month.Dollars > 12.51 {
		t.Errorf("%+v", month)
	}
	if question := asked.sent("GetCostAndUsage")[0]; !strings.Contains(question, `"p-1"`) || !strings.Contains(question, `"production"`) {
		t.Errorf("it asked for %s", question)
	}
	nothing := `{"ResultsByTime": [{"TimePeriod": {"Start": "2026-12-01", "End": "2026-12-27"}, "Groups": []}]}`
	for answer, says := range map[string]string{
		`{}`: "was just asked", `{"Errors": [{"TagKey": "forgeops-project"}]}`: "has not billed anything", "400 AccessDeniedException": "could not be asked to",
	} {
		cfg, _ := account(t, "x", map[string]string{"GetCostAndUsage": nothing, "UpdateCostAllocationTagsStatus": answer})
		if bill, err := Costs(context.Background(), cfg, "p-1", ""); err != nil || !strings.Contains(bill.Waiting, says) {
			t.Errorf("%s: %q %v", answer, bill.Waiting, err)
		}
	}
}

func TestEverythingThatRunsSaysHowItIs(t *testing.T) {
	output := base64.StdEncoding.EncodeToString([]byte("booting\nkernel panic\n"))
	cfg, _ := account(t, "eu-central-1", map[string]string{
		"DescribeTargetHealth": `<DescribeTargetHealthResponse><DescribeTargetHealthResult><TargetHealthDescriptions>
			<member><TargetHealth><State>healthy</State></TargetHealth></member><member><TargetHealth><State>draining</State></TargetHealth></member>
			<member><TargetHealth><State>unhealthy</State><Reason>Target.Timeout</Reason><Description>Request timed out</Description></TargetHealth></member>
			</TargetHealthDescriptions></DescribeTargetHealthResult></DescribeTargetHealthResponse>`,
		"GET /2015-03-31/functions/resize/configuration": `{"State": "Failed", "StateReason": "The image is gone"}`,
		"DescribeInstanceStatus": `<DescribeInstanceStatusResponse><instanceStatusSet><item><instanceState><name>running</name></instanceState>
			<instanceStatus><status>impaired</status></instanceStatus></item></instanceStatusSet></DescribeInstanceStatusResponse>`,
		"GetConsoleOutput": `<GetConsoleOutputResponse><output>` + output + `</output></GetConsoleOutputResponse>`,
		"DescribeAutoScalingGroups": `<DescribeAutoScalingGroupsResponse><DescribeAutoScalingGroupsResult><AutoScalingGroups><member><DesiredCapacity>2</DesiredCapacity>
			<Instances><member><LifecycleState>InService</LifecycleState><HealthStatus>Healthy</HealthStatus></member></Instances></member></AutoScalingGroups></DescribeAutoScalingGroupsResult></DescribeAutoScalingGroupsResponse>`,
		"DescribeScalingActivities": `<DescribeScalingActivitiesResponse><DescribeScalingActivitiesResult><Activities><member><StatusCode>Failed</StatusCode>
			<StatusMessage>no capacity</StatusMessage></member></Activities></DescribeScalingActivitiesResult></DescribeScalingActivitiesResponse>`,
		"DescribeDBInstances":             `<DescribeDBInstancesResponse><DescribeDBInstancesResult><DBInstances><DBInstance><DBInstanceStatus>storage-full</DBInstanceStatus></DBInstance></DBInstances></DescribeDBInstancesResult></DescribeDBInstancesResponse>`,
		"DescribeDBClusters":              `<DescribeDBClustersResponse><DescribeDBClustersResult><DBClusters><DBCluster><DBClusterIdentifier>orders</DBClusterIdentifier><Status>available</Status></DBCluster></DBClusters></DescribeDBClustersResult></DescribeDBClustersResponse>`,
		"GET /2020-05-31/distribution/D1": `<Distribution><Id>D1</Id><Status>Deployed</Status></Distribution>`,
	})
	state := func(resources ...string) []byte {
		var all []string
		for _, one := range resources {
			kind, attributes, _ := strings.Cut(one, " ")
			all = append(all, `{"mode": "managed", "type": "`+kind+`", "name": "x", "instances": [{"attributes": `+attributes+`}]}`)
		}
		return []byte(`{"version": 4, "resources": [` + strings.Join(all, ",") + `]}`)
	}
	parts, others, err := Running(context.Background(), cfg, state(
		`aws_lb_target_group {"id": "t", "arn": "t", "port": 4100, "health_check": [{"path": "/healthz"}]}`, `aws_lambda_function {"function_name": "resize"}`,
		`aws_instance {"id": "i-1"}`, `aws_autoscaling_group {"name": "workers"}`, `aws_db_instance {"identifier": "main"}`, `aws_rds_cluster {"cluster_identifier": "orders"}`,
		`aws_cloudfront_distribution {"id": "D1", "domain_name": "d1.example"}`, `aws_vpc {"id": "v"}`))
	if err != nil || others["aws_vpc"] != 1 {
		t.Fatal(others, err)
	}
	says := map[string][3]string{
		"aws_lb_target_group":         {"1 of 2 answer the health check", "on its way", "/healthz on port 4100 and says: Target.Timeout Request timed out"},
		"aws_lambda_function":         {"failed", "broken", "The image is gone"},
		"aws_instance":                {"running", "broken", "kernel panic"},
		"aws_autoscaling_group":       {"1 of 2 machines in service", "on its way", "Failed: no capacity"},
		"aws_db_instance":             {"storage-full", "broken", ""},
		"aws_rds_cluster":             {"available", "works", ""},
		"aws_cloudfront_distribution": {"Deployed", "works", ""},
	}
	for _, part := range parts {
		how := "on its way"
		if part.Healthy != nil {
			how = map[bool]string{true: "works", false: "broken"}[*part.Healthy]
		}
		if want := says[part.Type]; part.State != want[0] || how != want[1] || !strings.Contains(part.Evidence, want[2]) {
			t.Errorf("%s: %q %s %q", part.Type, part.State, how, part.Evidence)
		}
		delete(says, part.Type)
	}
	if len(says) != 0 {
		t.Errorf("nothing was said about %v", says)
	}
}

func TestAStateIsFoundWhereTheAccountKeepsIt(t *testing.T) {
	ctx, login := context.Background(), Login{Region: "eu-central-1", StateBucket: "kept", StateRegion: "eu-west-1"}
	full, empty := `{"version": 4, "resources": [{"mode": "managed", "type": "aws_vpc", "name": "v", "instances": [{"attributes": {}}]}]}`, `{"version": 4, "resources": []}`
	key := StateKey("Shop", "Production", "")
	if key != "shop/production/main/terraform.tfstate" || !slices.Contains(login.Backend(key), "region=eu-west-1") {
		t.Fatal(key, login.Backend(key))
	}
	other := StateKey("Shop", "Staging", "")
	list := `<ListBucketResult><Contents><Key>` + key + `</Key></Contents><Contents><Key>` + other + `</Key></Contents></ListBucketResult>`
	for body, want := range map[string]bool{full: true, empty: false} {
		cfg, _ := account(t, "eu-central-1", map[string]string{"HEAD /kept": "<ok/>", "GET /kept": list, "GET /kept/" + key: full, "GET /kept/" + other: body})
		if read, err := login.ReadState(ctx, cfg, key); err != nil || string(read) != full {
			t.Fatal(string(read), err)
		}
		if left, err := login.OtherEnvironments(ctx, cfg, "Shop", key); left != want || err != nil {
			t.Errorf("another environment with %s: %v %v", body, left, err)
		}
		if login.StateGone(ctx, cfg) {
			t.Error("the bucket is there")
		}
	}
	cfg, _ := account(t, "eu-central-1", map[string]string{"HEAD /kept": "404 NotFound", "GET /kept/" + key: "404 NoSuchKey"})
	if _, err := login.ReadState(ctx, cfg, key); !errors.Is(err, ErrNothingThere) || !login.StateGone(ctx, cfg) {
		t.Errorf("there is nothing: %v", err)
	}
}

func TestOnlyWhatIsNewOfAWebsiteIsSent(t *testing.T) {
	directory := t.TempDir()
	for name, body := range map[string]string{"index.html": "<h1>new</h1>", "css/site.css": "same", "logo.svg": "<svg/>"} {
		path := filepath.Join(directory, filepath.FromSlash(name))
		if err := errors.Join(os.MkdirAll(filepath.Dir(path), 0o755), os.WriteFile(path, []byte(body), 0o600)); err != nil {
			t.Fatal(err)
		}
	}
	// The digest is the one of "same", which S3 gives for a file that was sent in one piece.
	list := `<ListBucketResult><Contents><Key>css/site.css</Key><ETag>"51037a4a37730f52c8732586d3aaa316"</ETag></Contents>` +
		`<Contents><Key>old.html</Key><ETag>"x"</ETag></Contents><Contents><Key>old.css</Key><ETag>"x"</ETag></Contents></ListBucketResult>`
	cfg, asked := account(t, "x", map[string]string{"GET /site": list, "PUT /site/index.html": "<ok/>", "PUT /site/logo.svg": "<ok/>", "DELETE /site/old.html": "<ok/>",
		"POST /2020-05-31/distribution/D1/invalidation": "<Invalidation/>"})
	said := &strings.Builder{}
	sent, err := PublishSite(context.Background(), cfg, directory, "site", "D1", func(line string) { said.WriteString(line + "\n") })
	if err != nil || sent != 2 {
		t.Fatal(sent, err)
	}
	if !strings.Contains(said.String(), "2 of 3 files sent to site, 1 page(s) removed") || !slices.Contains(asked.calls, "DELETE /site/old.html") {
		t.Errorf("said %q, asked %v", said, asked.calls)
	}
	if last := asked.calls[len(asked.calls)-1]; !strings.HasSuffix(last, "/invalidation") {
		t.Errorf("CloudFront is told when everything is there, and not before: %v", asked.calls)
	}
	if _, err := PublishSite(context.Background(), cfg, t.TempDir(), "site", "", func(string) {}); err == nil {
		t.Error("an empty folder is no website")
	}
}

func TestEveryContainerOfATaskIsHeard(t *testing.T) {
	container := func(name string) string {
		return `{"name": "` + name + `", "logConfiguration": {"logDriver": "awslogs", "options": {"awslogs-group": "/ecs/shop", "awslogs-stream-prefix": "` + name + `"}}}`
	}
	cfg, asked := account(t, "x", map[string]string{
		"DescribeServices":       `{"services": [{"serviceName": "shop", "taskDefinition": "shop:1"}]}`,
		"DescribeTaskDefinition": `{"taskDefinition": {"containerDefinitions": [` + container("migration") + "," + container("api") + "," + container("worker") + `]}}`,
		"FilterLogEvents":        `{"events": [{"timestamp": 1000, "message": "a line"}]}`,
	})
	state := []byte(`{"version": 4, "resources": [{"mode": "managed", "type": "aws_ecs_service", "name": "app", "instances": [{"attributes": {"name": "shop"}}]}]}`)
	text, err := Logs(context.Background(), cfg, state, "aws_ecs_service.app", 100)
	if err != nil || strings.Count(text, "a line") != 3 {
		t.Fatalf("they share a group, as most do, and each has its own part of it: %q %v", text, err)
	}
	questions := strings.Join(asked.sent("FilterLogEvents"), "")
	for _, prefix := range []string{"migration/migration", "api/api", "worker/worker"} {
		if !strings.Contains(questions, `"logStreamNamePrefix":"`+prefix+`"`) {
			t.Errorf("nobody asked for %s", prefix)
		}
	}
}

func TestTheOneThatFailedIsHeardFirst(t *testing.T) {
	container := func(name string) string {
		return `{"name": "` + name + `", "logConfiguration": {"logDriver": "awslogs", "options": {"awslogs-group": "/ecs/shop", "awslogs-stream-prefix": "x"}}}`
	}
	cfg, asked := account(t, "x", map[string]string{
		"DescribeServices": `{"services": [{"serviceName": "shop", "taskDefinition": "shop:1", "desiredCount": 1, "runningCount": 0,
			"deployments": [{"status": "PRIMARY", "failedTasks": 3, "rolloutState": "FAILED"}]}]}`,
		"ListTasks": `{"taskArns": ["arn:aws:ecs:x:1:task/shop/77"]}`,
		"DescribeTasks": `{"tasks": [{"taskArn": "arn:aws:ecs:x:1:task/shop/77", "stoppedReason": "Essential container in task exited",
			"containers": [{"name": "proxy", "exitCode": 0}, {"name": "migration", "exitCode": 1}, {"name": "api"}]}]}`,
		"DescribeTaskDefinition": `{"taskDefinition": {"containerDefinitions": [` + container("proxy") + "," + container("migration") + "," + container("api") + `]}}`,
		"GetLogEvents":           `{"events": [{"timestamp": 1, "message": "no such table"}]}`,
	})
	state := []byte(`{"version": 4, "resources": [{"mode": "managed", "type": "aws_ecs_service", "name": "app", "instances": [{"attributes": {"name": "shop", "task_definition": "shop:1"}}]}]}`)
	parts, _, err := Running(context.Background(), cfg, state)
	if err != nil || len(parts) != 1 || !strings.Contains(parts[0].Evidence, "Log of migration:\nno such table") || strings.Contains(parts[0].Evidence, "Log of proxy") {
		t.Fatalf("%+v %v", parts, err)
	}
	if read := asked.sent("GetLogEvents"); len(read) != 1 || !strings.Contains(read[0], `"x/migration/77"`) {
		t.Errorf("read %v", read)
	}
}

// The address of a function said "Internal Server Error". Why, was only in its log.
func TestWhenNobodyAnswersWhatThePartsWroteIsReported(t *testing.T) {
	state := []byte(`{"version": 4, "resources": [
		{"mode": "managed", "type": "aws_lambda_function", "name": "web", "instances": [{"attributes": {"function_name": "shop-web"}}]},
		{"mode": "managed", "type": "aws_s3_bucket", "name": "files", "instances": [{"attributes": {}}]}]}`)
	cfg, _ := account(t, "eu-central-1", map[string]string{"FilterLogEvents": `{"events": [{"timestamp": 1, "message": "Error Type: Runtime.InvalidEntrypoint"}]}`})
	parts := []Part{{Address: "aws_lambda_function.web", Type: "aws_lambda_function", Name: "shop-web", HasLog: true}, {Address: "aws_s3_bucket.files", Name: "files"}}
	said := LogsOf(context.Background(), cfg, state, parts, 60)
	if len(said) != 1 || !strings.Contains(said["shop-web"], "Runtime.InvalidEntrypoint") {
		t.Errorf("said %v", said)
	}
	silent, _ := account(t, "eu-central-1", map[string]string{"FilterLogEvents": `400 AccessDeniedException`})
	if said := LogsOf(context.Background(), silent, state, parts, 60); len(said) != 0 {
		t.Errorf("a log that may not be read is no log: %v", said)
	}
}

func TestAFunctionIsNotWaitedForLikeAContainer(t *testing.T) {
	function, service := Part{Type: "aws_lambda_function"}, Part{Type: "aws_ecs_service"}
	if got := PatienceFor([]Part{function}, 5*time.Minute); got != 90*time.Second {
		t.Errorf("it starts with the first request or not at all: %v", got)
	}
	for _, parts := range [][]Part{{function, service}, {service}, {}} {
		if got := PatienceFor(parts, 5*time.Minute); got != 5*time.Minute {
			t.Errorf("%v: %v", parts, got)
		}
	}
	if got := PatienceFor([]Part{function}, time.Second); got != time.Second {
		t.Errorf("never longer than asked: %v", got)
	}
}

func TestAnAddressThatAnswersIsReached(t *testing.T) {
	status := http.StatusBadGateway
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) { http.Error(w, "nobody home", status) }))
	defer server.Close()
	if _, err := Answers(context.Background(), server.URL, 300*time.Millisecond); err == nil || !strings.Contains(err.Error(), "nobody home") {
		t.Errorf("what it said is part of why: %v", err)
	}
	status = http.StatusNotFound
	if said, err := Answers(context.Background(), strings.TrimPrefix(server.URL, "http://"), time.Second); err != nil || !strings.HasPrefix(said, "404") {
		t.Errorf("a program that says 404 runs: %q %v", said, err)
	}
}

func TestEveryLookSpeaksTheRightJSON(t *testing.T) {
	// The page reads these names. A renamed field would be an empty place on it.
	encoded, err := json.Marshal(Part{Address: "a", HasLog: true})
	if err != nil {
		t.Fatal(err)
	}
	for _, name := range []string{`"address"`, `"healthy":null`, `"has_log":true`} {
		if !strings.Contains(string(encoded), name) {
			t.Errorf("%s is missing in %s", name, encoded)
		}
	}
}
