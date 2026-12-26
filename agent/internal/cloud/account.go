// SPDX-License-Identifier: Apache-2.0

package cloud

import (
	"context"
	"fmt"
	"net"
	"os"
	"slices"
	"sort"
	"strings"
	"sync"
	"time"

	"github.com/aws/aws-sdk-go-v2/aws"
	"github.com/aws/aws-sdk-go-v2/service/ec2"
	ec2types "github.com/aws/aws-sdk-go-v2/service/ec2/types"
	"github.com/aws/aws-sdk-go-v2/service/ecs"
	"github.com/aws/aws-sdk-go-v2/service/iam"
	iamtypes "github.com/aws/aws-sdk-go-v2/service/iam/types"
	"github.com/aws/aws-sdk-go-v2/service/rds"
	"github.com/aws/aws-sdk-go-v2/service/resourceexplorer2"
	"github.com/aws/aws-sdk-go-v2/service/route53"
	"github.com/aws/aws-sdk-go-v2/service/s3"
	s3types "github.com/aws/aws-sdk-go-v2/service/s3/types"
	"github.com/aws/aws-sdk-go-v2/service/ssm"
)

// Account is what an engineer looks at before planning anything in somebody's account.
type Account struct {
	Identity
	// Region is the one this login works in, and RegionFrom where that came from: "chosen", "login", or "nowhere" when
	// neither the user nor the login names one. Then the list below is what to choose from.
	Region     string   `json:"region"`
	RegionFrom string   `json:"region_from"`
	Regions    []Region `json:"regions"`
	// Suggested is where most of the account is already, or else the region that is closest to this computer.
	Suggested string `json:"suggested"`
	// Domains are the public zones in Route 53, which decide whether a name and its certificate can be made at once.
	Domains    []string `json:"domains"`
	DefaultVPC string   `json:"default_vpc,omitempty"`
	Clusters   []string `json:"clusters"`
	Databases  []string `json:"databases"`
	// Resources is everything AWS lists in the account, in every region it may be used in.
	Resources []Resource `json:"resources"`
	// ResourcesComplete is false while AWS only lists what has a tag or is new. Its Resource Explorer has to be set up once.
	ResourcesComplete bool `json:"resources_complete"`
	// StateBucket is where the state goes, and StateReady whether it is there.
	StateBucket string `json:"state_bucket"`
	StateReady  bool   `json:"state_ready"`
	// Prices of the usual building blocks in this region, in US dollars. See `priceSheet`.
	Prices []SheetPrice `json:"prices"`
	// NotAllowed names what this login may not read. A plan has to do without it.
	NotAllowed []string `json:"not_allowed"`
	// MayNot are actions a deployment needs sooner or later and this login is refused, as far as AWS can tell beforehand.
	MayNot []string `json:"may_not"`
}

// Region is one the account may use.
type Region struct {
	Name  string `json:"name"`
	Place string `json:"place"`
	// Resources is how much of the account is there already.
	Resources int `json:"resources"`
	// Compared is what the same container costs there, with the cheapest region as 1.
	Compared float64 `json:"compared,omitempty"`
	// Milliseconds is how far away it is from this computer, there and back.
	Milliseconds int `json:"milliseconds,omitempty"`
}

// Resource is one thing in the account, whoever made it.
type Resource struct {
	ARN    string `json:"arn"`
	Type   string `json:"type"`
	Region string `json:"region"`
	Name   string `json:"name"`
	// Project is the ForgeOps project it belongs to, when it belongs to one.
	Project string `json:"project,omitempty"`
}

// mostResources is as many as are sent for one region. An account with more has them in its own console.
const mostResources = 1000

// StateBucketName is the same for every project in one account.
func StateBucketName(account, region string) string {
	return fmt.Sprintf("forgeops-state-%s-%s", account, region)
}

// Look reads the account. Every part of it may be refused, and the rest is still worth knowing.
func Look(ctx context.Context, cfg aws.Config, who Identity, regionFrom string) Account {
	found := Account{Identity: who, Region: cfg.Region, RegionFrom: regionFrom, Regions: []Region{}, Domains: []string{}, Clusters: []string{}, Databases: []string{},
		Resources: []Resource{}, Prices: []SheetPrice{}, NotAllowed: []string{}, MayNot: []string{}, StateBucket: StateBucketName(who.Account, cfg.Region)}
	var lock sync.Mutex
	var group sync.WaitGroup
	part := func(name string, read func() error) {
		group.Add(1)
		go func() {
			defer group.Done()
			if err := read(); err != nil && (Denied(err) || notActivated(err)) {
				lock.Lock()
				found.NotAllowed = append(found.NotAllowed, name)
				if name == "networks" && notActivated(err) {
					found.MayNot = append(found.MayNot, inANetwork...)
				}
				lock.Unlock()
			}
		}()
	}
	part("domains in Route 53", func() error {
		zones, err := route53.NewFromConfig(cfg).ListHostedZones(ctx, &route53.ListHostedZonesInput{})
		if err == nil {
			for _, zone := range zones.HostedZones {
				if zone.Config == nil || !zone.Config.PrivateZone {
					found.Domains = append(found.Domains, strings.TrimSuffix(aws.ToString(zone.Name), "."))
				}
			}
		}
		return err
	})
	part("networks", func() error {
		vpcs, err := ec2.NewFromConfig(cfg).DescribeVpcs(ctx, &ec2.DescribeVpcsInput{
			Filters: []ec2types.Filter{{Name: aws.String("is-default"), Values: []string{"true"}}}})
		if err == nil && len(vpcs.Vpcs) > 0 {
			found.DefaultVPC = aws.ToString(vpcs.Vpcs[0].VpcId)
		}
		return err
	})
	part("container clusters", func() error {
		clusters, err := ecs.NewFromConfig(cfg).ListClusters(ctx, &ecs.ListClustersInput{})
		if err == nil {
			for _, arn := range clusters.ClusterArns {
				_, name, _ := cutLast(arn, "/")
				found.Clusters = append(found.Clusters, name)
			}
		}
		return err
	})
	part("databases", func() error {
		databases, err := rds.NewFromConfig(cfg).DescribeDBInstances(ctx, &rds.DescribeDBInstancesInput{})
		if err == nil {
			for _, one := range databases.DBInstances {
				found.Databases = append(found.Databases, fmt.Sprintf("%s (%s, %s)", aws.ToString(one.DBInstanceIdentifier), aws.ToString(one.Engine), aws.ToString(one.DBInstanceClass)))
			}
		}
		return err
	})
	part("the state bucket", func() error {
		_, err := s3.NewFromConfig(cfg).HeadBucket(ctx, &s3.HeadBucketInput{Bucket: aws.String(found.StateBucket)})
		found.StateReady = err == nil
		if has(err, "NotFound", "NoSuchBucket", "404") {
			return nil
		}
		return err
	})
	part("prices", func() error {
		prices, err := priceSheet(ctx, NewPrices(cfg))
		found.Prices = prices
		return err
	})
	part("its own permissions", func() error {
		refused, err := mayNot(ctx, cfg, who)
		lock.Lock()
		defer lock.Unlock()
		found.MayNot = append(found.MayNot, refused...)
		return err
	})
	part("the list of regions", func() error {
		names, unlisted := regionsOf(ctx, cfg)
		if unlisted != nil && regionFrom != "nowhere" {
			names = []string{cfg.Region} // the login works there, whoever may read the list
		}
		regions, resources, complete, err := everywhere(ctx, cfg, names)
		found.Regions, found.Resources, found.ResourcesComplete = regions, resources, complete
		if unlisted != nil {
			return unlisted
		}
		return err
	})
	group.Wait()
	sort.Strings(found.NotAllowed)
	sort.Strings(found.MayNot)
	found.MayNot = slices.Compact(found.MayNot)
	found.Suggested = suggested(found)
	return found
}

func suggested(account Account) string {
	if account.RegionFrom != "nowhere" {
		return account.Region
	}
	best := Region{}
	for _, one := range account.Regions {
		switch {
		case best.Name == "", one.Resources > best.Resources,
			one.Resources == best.Resources && one.Milliseconds > 0 && (best.Milliseconds == 0 || one.Milliseconds < best.Milliseconds):
			best = one
		}
	}
	return nonEmpty(best.Name, account.Region)
}

// needed are the actions without which hardly anything can be deployed.
var needed = []string{"iam:CreateRole", "iam:PassRole", "s3:CreateBucket", "s3:PutObject", "ssm:PutParameter", "ecr:CreateRepository", "ecr:PutImage", "ecs:CreateService",
	"ecs:RegisterTaskDefinition", "logs:CreateLogGroup", "ec2:CreateSecurityGroup", "elasticloadbalancing:CreateLoadBalancer", "cloudfront:CreateDistribution",
	"lambda:CreateFunction", "rds:CreateDBInstance"}

// inANetwork are the ones that need EC2 to be activated, because what they make stands in a network.
var inANetwork = []string{"ec2:CreateSecurityGroup", "ecs:CreateService", "elasticloadbalancing:CreateLoadBalancer", "rds:CreateDBInstance"}

// notActivated is what a service answers that AWS has not switched on for this account. EC2 says that the login is wrong,
// although AWS has just said whose it is.
func notActivated(err error) bool {
	return has(err, "AuthFailure", "OptInRequired", "SubscriptionRequiredException")
}

// mayNot asks AWS what this login would be refused. The root user is refused nothing.
func mayNot(ctx context.Context, cfg aws.Config, who Identity) ([]string, error) {
	if who.Root {
		return nil, nil
	}
	arn := who.ARN
	if parts := strings.Split(arn, ":"); len(parts) > 5 && strings.HasPrefix(parts[5], "assumed-role/") {
		// A session is not a principal that has permissions, and its role is.
		parts[2], parts[5] = "iam", "role/"+strings.Split(parts[5], "/")[1]
		arn = strings.Join(parts, ":")
	}
	// Where it will happen belongs to the question: a company may allow one region, and without one all is refused.
	actions := map[string][]string{}
	for _, action := range needed {
		region := cfg.Region
		if strings.HasPrefix(action, "iam:") || strings.HasPrefix(action, "cloudfront:") {
			region = anywhere
		}
		actions[region] = append(actions[region], action)
	}
	var refused []string
	for region, names := range actions {
		answer, err := iam.NewFromConfig(cfg).SimulatePrincipalPolicy(ctx, &iam.SimulatePrincipalPolicyInput{PolicySourceArn: aws.String(arn), ActionNames: names,
			ContextEntries: []iamtypes.ContextEntry{{ContextKeyName: aws.String("aws:RequestedRegion"), ContextKeyType: iamtypes.ContextKeyTypeEnumString, ContextKeyValues: []string{region}}}})
		if err != nil {
			return nil, nil // a login that may not ask this may still be allowed all of it
		}
		for _, one := range answer.EvaluationResults {
			if one.EvalDecision != iamtypes.PolicyEvaluationDecisionTypeAllowed {
				refused = append(refused, aws.ToString(one.EvalActionName))
			}
		}
	}
	sort.Strings(refused)
	return refused, nil
}

// regionsOf are the regions the account may use.
func regionsOf(ctx context.Context, cfg aws.Config) ([]string, error) {
	enabled, err := ec2.NewFromConfig(cfg).DescribeRegions(ctx, &ec2.DescribeRegionsInput{})
	if err != nil {
		return nil, err
	}
	names := make([]string, 0, len(enabled.Regions))
	for _, one := range enabled.Regions {
		names = append(names, aws.ToString(one.RegionName))
	}
	return names, nil
}

// everywhere asks each of these regions what is in it. Things that belong to no region, such as roles and domains, are
// listed with the first one.
func everywhere(ctx context.Context, cfg aws.Config, names []string) ([]Region, []Resource, bool, error) {
	var err error
	compared, _ := NewPrices(cfg).ByRegion(ctx, fargate("ARM64", "vCPU-Hours:perCPU"))
	cheapest := 0.0
	for _, price := range compared {
		if cheapest == 0 || price < cheapest {
			cheapest = price
		}
	}
	regions := make([]Region, len(names))
	inside := make([][]Resource, len(names))
	refused := make([]error, len(names))
	complete := make([]bool, len(names))
	var group sync.WaitGroup
	for at, name := range names {
		group.Add(1)
		go func() {
			defer group.Done()
			there := cfg.Copy()
			there.Region = name
			inside[at], complete[at], refused[at] = resourcesIn(ctx, there)
			regions[at] = Region{Name: there.Region, Place: placeOf(ctx, cfg, there.Region), Resources: len(inside[at]), Milliseconds: distance(ctx, there.Region)}
			if price := compared[there.Region]; price > 0 {
				regions[at].Compared = round(price / cheapest)
			}
		}()
	}
	group.Wait()
	seen, all, everything := map[string]bool{}, []Resource{}, true
	for at, resources := range inside {
		for _, one := range resources {
			if !seen[one.ARN] {
				seen[one.ARN] = true
				all = append(all, one)
			}
		}
		everything = everything && (complete[at] || len(resources) == 0)
		if err == nil && Denied(refused[at]) {
			err = refused[at]
		}
	}
	sort.SliceStable(regions, func(a, b int) bool {
		if regions[a].Resources != regions[b].Resources {
			return regions[a].Resources > regions[b].Resources
		}
		if far, near := regions[a].Milliseconds, regions[b].Milliseconds; far != near {
			return far != 0 && (near == 0 || far < near)
		}
		return regions[a].Name < regions[b].Name
	})
	return regions, all, everything, err
}

// resourcesIn lists what AWS's Resource Explorer knows in one region. It answers without having been set up, and then
// leaves out what has no tag and is older than the answer.
func resourcesIn(ctx context.Context, cfg aws.Config) ([]Resource, bool, error) {
	client := resourceexplorer2.NewFromConfig(cfg)
	found := []Resource{}
	pages := resourceexplorer2.NewListResourcesPaginator(client, &resourceexplorer2.ListResourcesInput{MaxResults: aws.Int32(500)})
	for pages.HasMorePages() && len(found) < mostResources {
		page, err := pages.NextPage(ctx)
		if err != nil {
			return found, false, err
		}
		for _, one := range page.Resources {
			resource := Resource{ARN: aws.ToString(one.Arn), Type: aws.ToString(one.ResourceType), Region: aws.ToString(one.Region)}
			resource.Name = nameIn(resource.ARN)
			for _, property := range one.Properties {
				if aws.ToString(property.Name) != "tags" || property.Data == nil {
					continue
				}
				var tags []struct{ Key, Value string }
				if property.Data.UnmarshalSmithyDocument(&tags) == nil {
					for _, tag := range tags {
						switch tag.Key {
						case "Name":
							resource.Name = nonEmpty(tag.Value, resource.Name)
						case ProjectTag:
							resource.Project = tag.Value
						}
					}
				}
			}
			found = append(found, resource)
		}
	}
	index, err := client.GetIndex(ctx, &resourceexplorer2.GetIndexInput{})
	return stillThere(ctx, cfg, found), err == nil && index.State == "ACTIVE", nil
}

// stillThere leaves out what AWS goes on listing although it is over and costs nothing: every version of a container that
// ever ran, and a deleted cluster with the services it had.
func stillThere(ctx context.Context, cfg aws.Config, found []Resource) []Resource {
	clusters, deleted := []string{}, map[string]bool{}
	for _, one := range found {
		if one.Type == "ecs:cluster" && len(clusters) < 100 {
			clusters = append(clusters, one.ARN)
		}
	}
	if len(clusters) > 0 {
		if answer, err := ecs.NewFromConfig(cfg).DescribeClusters(ctx, &ecs.DescribeClustersInput{Clusters: clusters}); err == nil {
			for _, one := range answer.Clusters {
				deleted[aws.ToString(one.ClusterName)] = aws.ToString(one.Status) == "INACTIVE"
			}
		}
	}
	return slices.DeleteFunc(found, func(one Resource) bool {
		parts := strings.Split(one.ARN, "/")
		return one.Type == "ecs:tas"+"k-definition" || strings.HasPrefix(one.Type, "ecs:") && len(parts) > 1 && deleted[parts[1]]
	})
}

// ShowEverything sets AWS's Resource Explorer up in every region, so that nothing in the account stays unseen. It is free.
func ShowEverything(ctx context.Context, cfg aws.Config) error {
	enabled, err := ec2.NewFromConfig(cfg).DescribeRegions(ctx, &ec2.DescribeRegionsInput{})
	if err != nil {
		return err
	}
	names := []string{}
	for _, one := range enabled.Regions {
		names = append(names, aws.ToString(one.RegionName))
	}
	_, err = resourceexplorer2.NewFromConfig(cfg).CreateResourceExplorerSetup(ctx, &resourceexplorer2.CreateResourceExplorerSetupInput{
		RegionList: names, ViewName: aws.String("forgeops"), AggregatorRegions: []string{cfg.Region}})
	if has(err, "ConflictException") {
		return nil
	}
	return err
}

func nameIn(arn string) string {
	_, last, _ := cutLast(arn, ":")
	if _, name, found := cutLast(last, "/"); found {
		return name
	}
	return last
}

// distance measures one connection to a region. Its first answer takes the way there and back.
func distance(ctx context.Context, region string) int {
	if os.Getenv("AWS_ENDPOINT_URL") != "" {
		return 0 // this is not AWS
	}
	host := "ec2." + region + ".amazonaws.com:443"
	if strings.HasPrefix(region, "cn-") {
		host = "ec2." + region + ".amazonaws.com.cn:443"
	}
	address, err := net.ResolveTCPAddr("tcp", host)
	if err != nil {
		return 0
	}
	began := time.Now()
	connection, err := (&net.Dialer{Timeout: 3 * time.Second}).DialContext(ctx, "tcp", address.String())
	if err != nil {
		return 0
	}
	_ = connection.Close()
	return max(int(time.Since(began).Milliseconds()), 1)
}

// placeOf is where a region is, as AWS itself writes it.
func placeOf(ctx context.Context, cfg aws.Config, region string) string {
	answer, err := ssm.NewFromConfig(cfg).GetParameter(ctx, &ssm.GetParameterInput{Name: aws.String("/aws/service/global-infrastructure/regions/" + region + "/longName")})
	if err != nil || answer.Parameter == nil {
		return region
	}
	return aws.ToString(answer.Parameter.Value)
}

// PrepareState makes the bucket for the state: private, versioned, and only over HTTPS. Without the state nobody can change
// or remove what was made, so an older version of it can be taken back for three months.
func PrepareState(ctx context.Context, cfg aws.Config, who Identity) (string, error) {
	client, bucket := s3.NewFromConfig(cfg), aws.String(StateBucketName(who.Account, cfg.Region))
	input := &s3.CreateBucketInput{Bucket: bucket}
	if cfg.Region != "us-east-1" {
		input.CreateBucketConfiguration = &s3types.CreateBucketConfiguration{LocationConstraint: s3types.BucketLocationConstraint(cfg.Region)}
	}
	if _, err := client.CreateBucket(ctx, input); err != nil && !has(err, "BucketAlreadyOwnedByYou") {
		return "", err
	}
	yes := aws.Bool(true)
	if _, err := client.PutPublicAccessBlock(ctx, &s3.PutPublicAccessBlockInput{Bucket: bucket, PublicAccessBlockConfiguration: &s3types.PublicAccessBlockConfiguration{
		BlockPublicAcls: yes, BlockPublicPolicy: yes, IgnorePublicAcls: yes, RestrictPublicBuckets: yes}}); err != nil {
		return "", err
	}
	if _, err := client.PutBucketVersioning(ctx, &s3.PutBucketVersioningInput{Bucket: bucket, VersioningConfiguration: &s3types.VersioningConfiguration{
		Status: s3types.BucketVersioningStatusEnabled}}); err != nil {
		return "", err
	}
	partition := "aws"
	if parts := strings.Split(who.ARN, ":"); len(parts) > 1 && parts[1] != "" {
		partition = parts[1]
	}
	policy := fmt.Sprintf(`{"Version":"2012-10-17","Statement":[{"Sid":"OnlyHTTPS","Effect":"Deny","Principal":"*","Action":"s3:*",`+
		`"Resource":["arn:%[1]s:s3:::%[2]s","arn:%[1]s:s3:::%[2]s/*"],"Condition":{"Bool":{"aws:SecureTransport":"false"}}}]}`, partition, *bucket)
	if _, err := client.PutBucketPolicy(ctx, &s3.PutBucketPolicyInput{Bucket: bucket, Policy: aws.String(policy)}); err != nil {
		return "", err
	}
	_, err := client.PutBucketLifecycleConfiguration(ctx, &s3.PutBucketLifecycleConfigurationInput{Bucket: bucket, LifecycleConfiguration: &s3types.BucketLifecycleConfiguration{
		Rules: []s3types.LifecycleRule{{ID: aws.String("old-states"), Status: s3types.ExpirationStatusEnabled, Filter: &s3types.LifecycleRuleFilter{Prefix: aws.String("")},
			NoncurrentVersionExpiration:    &s3types.NoncurrentVersionExpiration{NoncurrentDays: aws.Int32(90)},
			AbortIncompleteMultipartUpload: &s3types.AbortIncompleteMultipartUpload{DaysAfterInitiation: aws.Int32(7)}}}}})
	return *bucket, err
}
