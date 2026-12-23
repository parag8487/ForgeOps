// SPDX-License-Identifier: Apache-2.0

package cloud

import (
	"context"
	"errors"
	"fmt"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/aws/aws-sdk-go-v2/aws"
	"github.com/aws/aws-sdk-go-v2/service/autoscaling"
	"github.com/aws/aws-sdk-go-v2/service/cloudwatch"
	cwtypes "github.com/aws/aws-sdk-go-v2/service/cloudwatch/types"
	"github.com/aws/aws-sdk-go-v2/service/costexplorer"
	cetypes "github.com/aws/aws-sdk-go-v2/service/costexplorer/types"
	"github.com/aws/aws-sdk-go-v2/service/ec2"
	"github.com/aws/aws-sdk-go-v2/service/ecs"
	"github.com/aws/aws-sdk-go-v2/service/rds"
)

const (
	// ProjectTag and EnvironmentTag are on everything a plan makes, so that its costs can be told from all others.
	ProjectTag     = "forgeops-project"
	EnvironmentTag = "forgeops-environment"
	loadDays       = 14
)

// measured is one figure of a part: a CloudWatch metric over the last two weeks.
type measured struct {
	figure, namespace, metric, statistic string
	dimensions                           map[string]string
}

func figuresOf(part Part) []measured {
	both := func(name, namespace, metric string, dimensions map[string]string) []measured {
		return []measured{{name + "_average", namespace, metric, "Average", dimensions}, {name + "_most", namespace, metric, "Maximum", dimensions}}
	}
	switch part.Type {
	case "aws_ecs_service":
		// The id is cluster/service behind the last colon of its ARN.
		_, path, _ := strings.Cut(part.ID, ":service/")
		cluster, name, found := strings.Cut(path, "/")
		if !found {
			return nil
		}
		at := map[string]string{"ClusterName": cluster, "ServiceName": name}
		return append(both("cpu", "AWS/ECS", "CPUUtilization", at), both("memory", "AWS/ECS", "MemoryUtilization", at)...)
	case "aws_db_instance":
		at := map[string]string{"DBInstanceIdentifier": part.Name}
		return append(both("cpu", "AWS/RDS", "CPUUtilization", at), measured{"free_storage_bytes_least", "AWS/RDS", "FreeStorageSpace", "Minimum", at},
			measured{"connections_most", "AWS/RDS", "DatabaseConnections", "Maximum", at})
	case "aws_instance":
		return both("cpu", "AWS/EC2", "CPUUtilization", map[string]string{"InstanceId": part.ID})
	case "aws_lambda_function":
		at := map[string]string{"FunctionName": part.Name}
		return []measured{{"calls", "AWS/Lambda", "Invocations", "Sum", at}, {"errors", "AWS/Lambda", "Errors", "Sum", at}, {"milliseconds_average", "AWS/Lambda", "Duration", "Average", at}}
	case "aws_lb_target_group":
		_, group, _ := cutLast(part.ID, ":")
		at := map[string]string{"TargetGroup": group}
		return []measured{{"unhealthy_most", "AWS/ApplicationELB", "UnHealthyHostCount", "Maximum", at}}
	}
	return nil
}

// Load adds what each part had to do in the last two weeks. How big something has to be is decided by that.
func Load(ctx context.Context, cfg aws.Config, parts []Part) error {
	type wanted struct {
		part   int
		figure measured
	}
	var all []wanted
	var queries []cwtypes.MetricDataQuery
	for at, part := range parts {
		for _, figure := range figuresOf(part) {
			var dimensions []cwtypes.Dimension
			for name, value := range figure.dimensions {
				dimensions = append(dimensions, cwtypes.Dimension{Name: aws.String(name), Value: aws.String(value)})
			}
			sort.Slice(dimensions, func(a, b int) bool { return *dimensions[a].Name < *dimensions[b].Name })
			queries = append(queries, cwtypes.MetricDataQuery{Id: aws.String("m" + strconv.Itoa(len(all))), MetricStat: &cwtypes.MetricStat{
				Metric: &cwtypes.Metric{Namespace: aws.String(figure.namespace), MetricName: aws.String(figure.metric), Dimensions: dimensions},
				Period: aws.Int32(24 * 3600), Stat: aws.String(figure.statistic)}})
			all = append(all, wanted{at, figure})
		}
	}
	if len(queries) == 0 {
		return nil
	}
	now := time.Now().UTC()
	answer, err := cloudwatch.NewFromConfig(cfg).GetMetricData(ctx, &cloudwatch.GetMetricDataInput{MetricDataQueries: queries,
		StartTime: aws.Time(now.AddDate(0, 0, -loadDays)), EndTime: aws.Time(now)})
	if err != nil {
		return err
	}
	for _, result := range answer.MetricDataResults {
		at, err := strconv.Atoi(strings.TrimPrefix(aws.ToString(result.Id), "m"))
		if err != nil || at >= len(all) || len(result.Values) == 0 {
			continue
		}
		value := result.Values[0]
		for _, next := range result.Values[1:] {
			switch all[at].figure.statistic {
			case "Maximum":
				value = max(value, next)
			case "Minimum":
				value = min(value, next)
			default:
				value += next
			}
		}
		if all[at].figure.statistic == "Average" {
			value /= float64(len(result.Values))
		}
		part := &parts[all[at].part]
		if part.Figures == nil {
			part.Figures = map[string]float64{}
		}
		part.Figures[all[at].figure.figure] = round(value)
	}
	return nil
}

// Bill is what a project really cost.
type Bill struct {
	Months []Month `json:"months"`
	// Waiting says why there are no figures yet: AWS shows costs by project only a day after it was told to.
	Waiting string `json:"waiting,omitempty"`
}

// Month is one month of it, by service.
type Month struct {
	From     string        `json:"from"`
	Dollars  float64       `json:"dollars"`
	Services []ServiceCost `json:"services"`
}

// ServiceCost is one service's share of a month.
type ServiceCost struct {
	Name    string  `json:"name"`
	Dollars float64 `json:"dollars"`
}

// Costs reads this month and the two before it. AWS charges a cent for each look, so it is only done when somebody asks.
func Costs(ctx context.Context, cfg aws.Config, project, environment string) (Bill, error) {
	at := cfg.Copy()
	at.Region = "us-east-1" // the bill is kept there, whatever the region
	client := costexplorer.NewFromConfig(at)
	tag := func(name, value string) cetypes.Expression {
		return cetypes.Expression{Tags: &cetypes.TagValues{Key: aws.String(name), Values: []string{value}}}
	}
	filter := tag(ProjectTag, project)
	if environment != "" {
		filter = cetypes.Expression{And: []cetypes.Expression{tag(ProjectTag, project), tag(EnvironmentTag, environment)}}
	}
	now := time.Now().UTC()
	first := time.Date(now.Year(), now.Month(), 1, 0, 0, 0, 0, time.UTC)
	answer, err := client.GetCostAndUsage(ctx, &costexplorer.GetCostAndUsageInput{
		TimePeriod:  &cetypes.DateInterval{Start: aws.String(first.AddDate(0, -2, 0).Format("2006-01-02")), End: aws.String(now.AddDate(0, 0, 1).Format("2006-01-02"))},
		Granularity: cetypes.GranularityMonthly, Metrics: []string{"UnblendedCost"}, Filter: &filter,
		GroupBy: []cetypes.GroupDefinition{{Type: cetypes.GroupDefinitionTypeDimension, Key: aws.String("SERVICE")}},
	})
	if err != nil {
		return Bill{}, err
	}
	bill, any := Bill{Months: []Month{}}, false
	for _, period := range answer.ResultsByTime {
		month := Month{From: aws.ToString(period.TimePeriod.Start), Services: []ServiceCost{}}
		for _, group := range period.Groups {
			amount, _ := strconv.ParseFloat(aws.ToString(group.Metrics["UnblendedCost"].Amount), 64)
			if amount > 0 && len(group.Keys) > 0 {
				any = true
				month.Dollars += amount
				month.Services = append(month.Services, ServiceCost{Name: group.Keys[0], Dollars: round(amount)})
			}
		}
		month.Dollars = round(month.Dollars)
		sort.Slice(month.Services, func(a, b int) bool { return month.Services[a].Dollars > month.Services[b].Dollars })
		bill.Months = append(bill.Months, month)
	}
	if !any {
		bill.Waiting = showCostsByProject(ctx, client)
	}
	return bill, nil
}

// showCostsByProject asks AWS to tell this project's costs apart. It can only do that once the tags have been seen on a bill.
func showCostsByProject(ctx context.Context, client *costexplorer.Client) string {
	active := cetypes.CostAllocationTagStatusActive
	answer, err := client.UpdateCostAllocationTagsStatus(ctx, &costexplorer.UpdateCostAllocationTagsStatusInput{CostAllocationTagsStatus: []cetypes.CostAllocationTagStatusEntry{
		{TagKey: aws.String(ProjectTag), Status: active}, {TagKey: aws.String(EnvironmentTag), Status: active}}})
	switch {
	case err != nil:
		return "AWS does not tell this project's costs apart yet, and could not be asked to: " + Explain(err)
	case len(answer.Errors) > 0:
		return "AWS has not billed anything of this project yet. The first figures come about a day after the first resource."
	}
	return "AWS was just asked to tell this project's costs apart. The first figures come within a day."
}

// Restart starts everything again that can be started again without losing anything. New containers are up before the old
// ones go.
func Restart(ctx context.Context, cfg aws.Config, state []byte) ([]string, error) {
	return act(ctx, cfg, state, "started again", map[string]action{
		"aws_ecs_service": startAgain, "aws_ecs_express_gateway_service": startAgain,
		"aws_instance": func(ctx context.Context, cfg aws.Config, r planned) error {
			_, err := ec2.NewFromConfig(cfg).RebootInstances(ctx, &ec2.RebootInstancesInput{InstanceIds: []string{r.text("id")}})
			return err
		},
		"aws_autoscaling_group": func(ctx context.Context, cfg aws.Config, r planned) error {
			_, err := autoscaling.NewFromConfig(cfg).StartInstanceRefresh(ctx, &autoscaling.StartInstanceRefreshInput{AutoScalingGroupName: aws.String(nonEmpty(r.text("name"), r.text("id")))})
			return err
		},
	})
}

// ReadAgain starts the containers again that have been running since before `changed`, because they read their values when
// they start. The ones a deployment has just replaced have read the new ones.
func ReadAgain(ctx context.Context, cfg aws.Config, state []byte, changed time.Time) ([]string, error) {
	older := func(ctx context.Context, cfg aws.Config, r planned) error {
		answer, err := ecs.NewFromConfig(cfg).DescribeServices(ctx, &ecs.DescribeServicesInput{Cluster: aws.String(clusterOf(r)), Services: []string{serviceOf(r)}})
		if err != nil {
			return err
		}
		for _, service := range answer.Services {
			for _, one := range service.Deployments {
				if aws.ToString(one.Status) == "PRIMARY" && one.CreatedAt != nil && one.CreatedAt.After(changed) {
					return errNotNeeded
				}
			}
		}
		return startAgain(ctx, cfg, r)
	}
	return act(ctx, cfg, state, "started again", map[string]action{"aws_ecs_service": older, "aws_ecs_express_gateway_service": older})
}

// Pause stops what is billed by the hour and can be started again as it was. What is stored stays.
func Pause(ctx context.Context, cfg aws.Config, state []byte) ([]string, error) {
	return act(ctx, cfg, state, "stopped", map[string]action{
		"aws_ecs_service": func(ctx context.Context, cfg aws.Config, r planned) error { return containersOf(ctx, cfg, r, 0) },
		"aws_instance": func(ctx context.Context, cfg aws.Config, r planned) error {
			_, err := ec2.NewFromConfig(cfg).StopInstances(ctx, &ec2.StopInstancesInput{InstanceIds: []string{r.text("id")}})
			return err
		},
		"aws_db_instance": func(ctx context.Context, cfg aws.Config, r planned) error {
			_, err := rds.NewFromConfig(cfg).StopDBInstance(ctx, &rds.StopDBInstanceInput{DBInstanceIdentifier: aws.String(r.text("identifier"))})
			if has(err, "InvalidDBInstanceState") {
				return errNotNeeded
			}
			return err
		},
	})
}

// Resume starts again what Pause has stopped. The database is first in time as well: an application that finds none gives up.
func Resume(ctx context.Context, cfg aws.Config, state []byte) ([]string, error) {
	return act(ctx, cfg, state, "started", map[string]action{
		"aws_db_instance": func(ctx context.Context, cfg aws.Config, r planned) error {
			_, err := rds.NewFromConfig(cfg).StartDBInstance(ctx, &rds.StartDBInstanceInput{DBInstanceIdentifier: aws.String(r.text("identifier"))})
			if has(err, "InvalidDBInstanceState") {
				return errNotNeeded
			}
			return err
		},
		"aws_instance": func(ctx context.Context, cfg aws.Config, r planned) error {
			_, err := ec2.NewFromConfig(cfg).StartInstances(ctx, &ec2.StartInstancesInput{InstanceIds: []string{r.text("id")}})
			return err
		},
		"aws_ecs_service": func(ctx context.Context, cfg aws.Config, r planned) error {
			return containersOf(ctx, cfg, r, int32(max(r.number("desired_count", 1), 1)))
		},
	})
}

type action func(ctx context.Context, cfg aws.Config, r planned) error

// errNotNeeded means that a part is already as it should be.
var errNotNeeded = errors.New("nothing to do")

// act does one thing with every part it is known for, databases first, and names the ones it was done with.
func act(ctx context.Context, cfg aws.Config, state []byte, what string, known map[string]action) ([]string, error) {
	resources, err := StateResources(state)
	if err != nil {
		return nil, err
	}
	sort.SliceStable(resources, func(a, b int) bool {
		return resources[a].Type == "aws_db_instance" && resources[b].Type != "aws_db_instance"
	})
	done := []string{}
	for _, one := range resources {
		if known[one.Type] == nil {
			continue
		}
		switch err := known[one.Type](ctx, cfg, one); {
		case errors.Is(err, errNotNeeded):
		case err != nil:
			return done, fmt.Errorf("%s could not be %s: %w", one.Address, what, err)
		default:
			done = append(done, one.Address)
		}
	}
	return done, nil
}

func clusterOf(r planned) string { return nonEmpty(r.text("cluster"), "default") }

func serviceOf(r planned) string {
	return nonEmpty(r.text("service_arn"), nonEmpty(r.text("arn"), nonEmpty(r.text("name"), r.text("id"))))
}

func startAgain(ctx context.Context, cfg aws.Config, r planned) error {
	_, err := ecs.NewFromConfig(cfg).UpdateService(ctx, &ecs.UpdateServiceInput{Cluster: aws.String(clusterOf(r)), Service: aws.String(serviceOf(r)), ForceNewDeployment: true})
	return err
}

func containersOf(ctx context.Context, cfg aws.Config, r planned, count int32) error {
	_, err := ecs.NewFromConfig(cfg).UpdateService(ctx, &ecs.UpdateServiceInput{Cluster: aws.String(clusterOf(r)), Service: aws.String(serviceOf(r)), DesiredCount: aws.Int32(count)})
	return err
}
