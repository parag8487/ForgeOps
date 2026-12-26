// SPDX-License-Identifier: Apache-2.0

package cloud

import (
	"context"
	"encoding/base64"
	"fmt"
	"io"
	"net/http"
	"sort"
	"strings"
	"sync"
	"time"

	"github.com/aws/aws-sdk-go-v2/aws"
	"github.com/aws/aws-sdk-go-v2/service/autoscaling"
	"github.com/aws/aws-sdk-go-v2/service/cloudfront"
	"github.com/aws/aws-sdk-go-v2/service/cloudwatchlogs"
	"github.com/aws/aws-sdk-go-v2/service/ec2"
	"github.com/aws/aws-sdk-go-v2/service/ecs"
	ecstypes "github.com/aws/aws-sdk-go-v2/service/ecs/types"
	"github.com/aws/aws-sdk-go-v2/service/elasticloadbalancingv2"
	elbtypes "github.com/aws/aws-sdk-go-v2/service/elasticloadbalancingv2/types"
	"github.com/aws/aws-sdk-go-v2/service/lambda"
	lambdatypes "github.com/aws/aws-sdk-go-v2/service/lambda/types"
	"github.com/aws/aws-sdk-go-v2/service/rds"
)

// Part is one resource that runs something, as it is now.
type Part struct {
	Address string `json:"address"`
	Type    string `json:"type"`
	Name    string `json:"name"`
	ID      string `json:"id"`
	// State is what AWS says about it. Healthy is what that means, and nil while it is still on its way.
	State   string `json:"state"`
	Healthy *bool  `json:"healthy"`
	Detail  string `json:"detail,omitempty"`
	Console string `json:"console,omitempty"`
	// HasLog says that `Logs` can read what it has written.
	HasLog bool `json:"has_log"`
	// Figures are its load over the last two weeks. See `Load`.
	Figures map[string]float64 `json:"figures,omitempty"`
	// Evidence is what AWS and the program itself said when it does not work, in the words of both.
	Evidence string `json:"evidence,omitempty"`
	// hopeless means that waiting longer changes nothing.
	hopeless bool
}

var (
	works  = aws.Bool(true)
	broken = aws.Bool(false)
)

type lookAt func(ctx context.Context, cfg aws.Config, r planned, part *Part) error

// looks holds what is known about finding out whether something runs, by the type of the resource.
var looks = map[string]lookAt{
	"aws_ecs_service":                 lookAtService,
	"aws_ecs_express_gateway_service": lookAtService,
	"aws_lb_target_group":             lookAtTargets,
	"aws_lambda_function":             lookAtFunction,
	"aws_instance":                    lookAtMachine,
	"aws_autoscaling_group":           lookAtMachines,
	"aws_db_instance":                 lookAtDatabase,
	"aws_rds_cluster":                 lookAtDatabaseCluster,
	"aws_cloudfront_distribution":     lookAtDistribution,
}

// Running looks at everything in the state that runs something. The rest is counted by type: networks and permissions are
// part of what somebody owns, and there is nothing to see in them.
func Running(ctx context.Context, cfg aws.Config, state []byte) ([]Part, map[string]int, error) {
	resources, err := StateResources(state)
	if err != nil {
		return nil, nil, err
	}
	parts, others := []Part{}, map[string]int{}
	var known []planned
	for _, one := range resources {
		if looks[one.Type] == nil {
			others[one.Type]++
			continue
		}
		known = append(known, one)
		parts = append(parts, Part{Address: one.Address, Type: one.Type, Name: nonEmpty(one.text("name"), nonEmpty(one.text("identifier"), nonEmpty(one.text("function_name"), one.Name))),
			ID: one.text("id"), Console: consoleOf(cfg.Region, one), HasLog: writes[one.Type]})
	}
	var group sync.WaitGroup
	for at := range parts {
		group.Add(1)
		go func() {
			defer group.Done()
			if err := looks[known[at].Type](ctx, cfg, known[at], &parts[at]); err != nil {
				parts[at].State, parts[at].Detail = "not known", Explain(err)
			}
		}()
	}
	group.Wait()
	sort.SliceStable(parts, func(a, b int) bool { return parts[a].Type < parts[b].Type })
	return parts, others, nil
}

// PatienceFor says how long an address may take to answer. A function starts with the request or fails with it, so there is
// nothing to wait for but the permissions AWS is still spreading.
func PatienceFor(parts []Part, most time.Duration) time.Duration {
	for _, part := range parts {
		if part.Type != "aws_lambda_function" {
			return most
		}
	}
	if len(parts) == 0 {
		return most
	}
	return min(most, 90*time.Second)
}

// Watch follows what was just deployed until everything is steady, something cannot recover, or the time is over.
func Watch(ctx context.Context, cfg aws.Config, state []byte, wait time.Duration, say func(string)) ([]Part, error) {
	ctx, cancel := context.WithTimeout(ctx, wait)
	defer cancel()
	said := map[string]string{}
	pause := 4 * time.Second
	for {
		parts, _, err := Running(ctx, cfg, state)
		if err != nil {
			return nil, err
		}
		steady, over := true, false
		for _, part := range parts {
			if part.Healthy == nil || !*part.Healthy {
				steady = false
			}
			over = over || part.hopeless
			if line := part.Name + ": " + part.State + prefixed(part.Detail); line != said[part.Address] {
				said[part.Address] = line
				say(line)
			}
		}
		if steady || over {
			return parts, nil
		}
		select {
		case <-ctx.Done():
			// Whatever is not steady by now does not work.
			for at := range parts {
				if parts[at].Healthy == nil {
					parts[at].Healthy = broken
					parts[at].Detail = strings.TrimSpace("it was not ready in time. " + parts[at].Detail)
				}
			}
			return parts, nil
		case <-time.After(pause):
			pause = min(pause*3/2, 15*time.Second)
		}
	}
}

func prefixed(detail string) string {
	if detail == "" {
		return ""
	}
	return " (" + detail + ")"
}

// ── one kind of resource each ────────────────────────────────────────────────

func lookAtService(ctx context.Context, cfg aws.Config, r planned, part *Part) error {
	client := ecs.NewFromConfig(cfg)
	cluster := aws.String(clusterOf(r))
	answer, err := client.DescribeServices(ctx, &ecs.DescribeServicesInput{Cluster: cluster, Services: []string{serviceOf(r)}})
	if err != nil {
		return err
	}
	if len(answer.Services) == 0 {
		part.State, part.Healthy, part.hopeless = "gone", broken, true
		return nil
	}
	service := answer.Services[0]
	part.State = fmt.Sprintf("%d of %d running", service.RunningCount, service.DesiredCount)
	if service.DesiredCount == 0 && service.RunningCount == 0 {
		part.State, part.Healthy = "paused", works
		return nil
	}
	if deployed, runs := revision(r.text("task_definition")), revision(aws.ToString(service.TaskDefinition)); deployed != "" && deployed != runs {
		part.Healthy, part.hopeless = broken, true
		part.Detail = fmt.Sprintf("it runs %s and not %s, which was deployed. AWS goes back by itself when a new version does not start", runs, deployed)
		part.Evidence = whyTasksStop(ctx, cfg, client, cluster, service)
		return nil
	}
	enough := service.RunningCount >= service.DesiredCount
	var failed int32
	rollout, reason := ecstypes.DeploymentRolloutState(""), ""
	for _, one := range service.Deployments {
		if aws.ToString(one.Status) == "PRIMARY" {
			failed, rollout, reason = one.FailedTasks, one.RolloutState, aws.ToString(one.RolloutStateReason)
		}
	}
	switch {
	case rollout == ecstypes.DeploymentRolloutStateFailed:
		part.Healthy, part.Detail, part.hopeless = broken, reason, true
	case failed >= 3 && service.RunningCount == 0:
		part.Healthy, part.Detail, part.hopeless = broken, fmt.Sprintf("it was started %d times and stopped every time", failed), true
	case rollout == ecstypes.DeploymentRolloutStateInProgress:
		part.Detail = "a new version is being started"
	case enough:
		part.Healthy = works
	}
	if part.hopeless || failed > 0 {
		part.Evidence = whyTasksStop(ctx, cfg, client, cluster, service)
	}
	return nil
}

// revision is the name and the number of a task definition, or nothing when only its name is known.
func revision(definition string) string {
	if _, name, _ := cutLast(definition, "/"); strings.Contains(name, ":") {
		return name
	}
	return ""
}

// whyTasksStop collects what somebody would click together in the console: the service's last events, why its tasks ended,
// and the last lines of each container's log.
func whyTasksStop(ctx context.Context, cfg aws.Config, client *ecs.Client, cluster *string, service ecstypes.Service) string {
	var told []string
	for at, event := range service.Events {
		if at == 6 {
			break
		}
		told = append(told, "Event: "+aws.ToString(event.Message))
	}
	stopped, err := client.ListTasks(ctx, &ecs.ListTasksInput{Cluster: cluster, ServiceName: service.ServiceName, DesiredStatus: ecstypes.DesiredStatusStopped, MaxResults: aws.Int32(3)})
	if err != nil || len(stopped.TaskArns) == 0 {
		return strings.Join(told, "\n")
	}
	tasks, err := client.DescribeTasks(ctx, &ecs.DescribeTasksInput{Cluster: cluster, Tasks: stopped.TaskArns})
	if err != nil {
		return strings.Join(told, "\n")
	}
	streams := streamsOf(ctx, client, service)
	heard := map[string]bool{}
	listen := func(name, id string) {
		if where := streams[name]; where[0] != "" && !heard[name] {
			if lines := lastLines(ctx, cfg, where[0], where[1]+"/"+name+"/"+id, 60); lines != "" {
				told, heard[name] = append(told, "Log of "+name+":\n"+lines), true
			}
		}
	}
	for _, task := range tasks.Tasks {
		told = append(told, "A task stopped: "+aws.ToString(task.StoppedReason))
		_, id, _ := cutLast(aws.ToString(task.TaskArn), "/")
		for _, container := range task.Containers {
			name := aws.ToString(container.Name)
			line := "Container " + name + ":"
			if container.ExitCode != nil {
				line += fmt.Sprintf(" exit code %d", *container.ExitCode)
			}
			told = append(told, strings.TrimSpace(line+" "+aws.ToString(container.Reason)))
			// What the one that failed has written is what somebody needs. The others only stopped with it.
			if container.ExitCode != nil && *container.ExitCode != 0 {
				listen(name, id)
			}
		}
	}
	for _, task := range tasks.Tasks {
		_, id, _ := cutLast(aws.ToString(task.TaskArn), "/")
		for _, container := range task.Containers {
			if len(heard) == 0 {
				listen(aws.ToString(container.Name), id)
			}
		}
	}
	return strings.Join(told, "\n")
}

func lastLines(ctx context.Context, cfg aws.Config, group, stream string, count int32) string {
	answer, err := cloudwatchlogs.NewFromConfig(cfg).GetLogEvents(ctx, &cloudwatchlogs.GetLogEventsInput{LogGroupName: aws.String(group), LogStreamName: aws.String(stream),
		Limit: aws.Int32(count), StartFromHead: aws.Bool(false)})
	if err != nil {
		return ""
	}
	var lines []string
	for _, event := range answer.Events {
		lines = append(lines, strings.TrimRight(aws.ToString(event.Message), "\r\n"))
	}
	return strings.Join(lines, "\n")
}

func lookAtTargets(ctx context.Context, cfg aws.Config, r planned, part *Part) error {
	answer, err := elasticloadbalancingv2.NewFromConfig(cfg).DescribeTargetHealth(ctx, &elasticloadbalancingv2.DescribeTargetHealthInput{TargetGroupArn: aws.String(r.text("arn"))})
	if err != nil {
		return err
	}
	healthy, leaving := 0, 0
	for _, target := range answer.TargetHealthDescriptions {
		if target.TargetHealth == nil {
			continue
		}
		switch target.TargetHealth.State {
		case elbtypes.TargetHealthStateEnumHealthy, elbtypes.TargetHealthStateEnumUnused, elbtypes.TargetHealthStateEnumUnavailable:
			healthy++
		case elbtypes.TargetHealthStateEnumDraining:
			leaving++
		default:
			part.Detail = strings.TrimSpace(string(target.TargetHealth.Reason) + " " + aws.ToString(target.TargetHealth.Description))
		}
	}
	all := len(answer.TargetHealthDescriptions) - leaving
	part.State = fmt.Sprintf("%d of %d answer the health check", healthy, all)
	if all > 0 && healthy == all {
		part.Healthy = works
	}
	if part.Healthy == nil && part.Detail != "" {
		part.Evidence = "The load balancer asks " + nonEmpty(r.block("health_check").text("path"), "/") + " on port " + r.text("port") + " and says: " + part.Detail
	}
	return nil
}

func lookAtFunction(ctx context.Context, cfg aws.Config, r planned, part *Part) error {
	answer, err := lambda.NewFromConfig(cfg).GetFunctionConfiguration(ctx, &lambda.GetFunctionConfigurationInput{FunctionName: aws.String(r.text("function_name"))})
	if err != nil {
		return err
	}
	part.State = strings.ToLower(string(answer.State))
	part.Detail = strings.TrimSpace(aws.ToString(answer.StateReason) + " " + aws.ToString(answer.LastUpdateStatusReason))
	switch {
	case answer.State == lambdatypes.StateFailed || answer.LastUpdateStatus == lambdatypes.LastUpdateStatusFailed:
		part.Healthy, part.hopeless, part.Evidence = broken, true, part.Detail
	case answer.State == lambdatypes.StatePending || answer.LastUpdateStatus == lambdatypes.LastUpdateStatusInProgress:
	default:
		part.Healthy = works
	}
	return nil
}

func lookAtMachine(ctx context.Context, cfg aws.Config, r planned, part *Part) error {
	client := ec2.NewFromConfig(cfg)
	answer, err := client.DescribeInstanceStatus(ctx, &ec2.DescribeInstanceStatusInput{InstanceIds: []string{r.text("id")}, IncludeAllInstances: aws.Bool(true)})
	if err != nil {
		return err
	}
	if len(answer.InstanceStatuses) == 0 || answer.InstanceStatuses[0].InstanceState == nil {
		part.State = "not known"
		return nil
	}
	status := answer.InstanceStatuses[0]
	part.State = string(status.InstanceState.Name)
	checks := ""
	if status.InstanceStatus != nil {
		checks = string(status.InstanceStatus.Status)
	}
	switch {
	case part.State == "running" && (checks == "ok" || checks == "not-applicable"):
		part.Healthy = works
	case checks == "impaired" || part.State == "terminated" || part.State == "stopped":
		part.Healthy, part.hopeless, part.Detail = broken, true, "status check: "+nonEmpty(checks, part.State)
	default:
		part.Detail = "still starting"
	}
	if part.Healthy == nil || !*part.Healthy {
		if output, err := client.GetConsoleOutput(ctx, &ec2.GetConsoleOutputInput{InstanceId: aws.String(r.text("id")), Latest: aws.Bool(true)}); err == nil {
			if text, err := base64.StdEncoding.DecodeString(aws.ToString(output.Output)); err == nil && len(text) > 0 {
				lines := strings.Split(strings.TrimSpace(string(text)), "\n")
				part.Evidence = "The machine's own output:\n" + strings.Join(lines[max(len(lines)-60, 0):], "\n")
			}
		}
	}
	return nil
}

func lookAtMachines(ctx context.Context, cfg aws.Config, r planned, part *Part) error {
	client, name := autoscaling.NewFromConfig(cfg), nonEmpty(r.text("name"), r.text("id"))
	answer, err := client.DescribeAutoScalingGroups(ctx, &autoscaling.DescribeAutoScalingGroupsInput{AutoScalingGroupNames: []string{name}})
	if err != nil {
		return err
	}
	if len(answer.AutoScalingGroups) == 0 {
		part.State, part.Healthy, part.hopeless = "gone", broken, true
		return nil
	}
	group, running := answer.AutoScalingGroups[0], int32(0)
	for _, one := range group.Instances {
		if one.LifecycleState == "InService" && aws.ToString(one.HealthStatus) == "Healthy" {
			running++
		}
	}
	wanted := aws.ToInt32(group.DesiredCapacity)
	part.State = fmt.Sprintf("%d of %d machines in service", running, wanted)
	if running >= wanted {
		part.Healthy = works
		return nil
	}
	if last, err := client.DescribeScalingActivities(ctx, &autoscaling.DescribeScalingActivitiesInput{AutoScalingGroupName: aws.String(name), MaxRecords: aws.Int32(3)}); err == nil {
		var told []string
		for _, one := range last.Activities {
			told = append(told, string(one.StatusCode)+": "+nonEmpty(aws.ToString(one.StatusMessage), aws.ToString(one.Description)))
			if one.StatusCode == "Failed" {
				part.Detail = aws.ToString(one.StatusMessage)
			}
		}
		part.Evidence = strings.Join(told, "\n")
	}
	return nil
}

func lookAtDatabaseCluster(ctx context.Context, cfg aws.Config, r planned, part *Part) error {
	answer, err := rds.NewFromConfig(cfg).DescribeDBClusters(ctx, &rds.DescribeDBClustersInput{DBClusterIdentifier: aws.String(nonEmpty(r.text("cluster_identifier"), r.text("id")))})
	if err != nil {
		return err
	}
	if len(answer.DBClusters) > 0 {
		part.Name, part.State = aws.ToString(answer.DBClusters[0].DBClusterIdentifier), aws.ToString(answer.DBClusters[0].Status)
	}
	if part.State == "available" {
		part.Healthy = works
	}
	return nil
}

func lookAtDatabase(ctx context.Context, cfg aws.Config, r planned, part *Part) error {
	answer, err := rds.NewFromConfig(cfg).DescribeDBInstances(ctx, &rds.DescribeDBInstancesInput{DBInstanceIdentifier: aws.String(nonEmpty(r.text("identifier"), r.text("id")))})
	if err != nil {
		return err
	}
	if len(answer.DBInstances) > 0 {
		part.State = aws.ToString(answer.DBInstances[0].DBInstanceStatus)
	}
	switch {
	case part.State == "available":
		part.Healthy = works
	case part.State == "failed" || part.State == "storage-full" || strings.HasPrefix(part.State, "incompatible") || strings.HasPrefix(part.State, "inaccessible"):
		part.Healthy, part.hopeless = broken, true
	}
	return nil
}

func lookAtDistribution(ctx context.Context, cfg aws.Config, r planned, part *Part) error {
	answer, err := cloudfront.NewFromConfig(cfg).GetDistribution(ctx, &cloudfront.GetDistributionInput{Id: aws.String(r.text("id"))})
	if err != nil {
		return err
	}
	part.Name, part.State = nonEmpty(r.text("domain_name"), part.Name), aws.ToString(answer.Distribution.Status)
	if strings.EqualFold(part.State, "Deployed") {
		part.Healthy = works
	}
	return nil
}

func consoleOf(region string, r planned) string {
	base := "https://" + region + ".console.aws.amazon.com/"
	switch r.Type {
	case "aws_ecs_service":
		_, cluster, _ := cutLast(r.text("cluster"), "/")
		return base + "ecs/v2/clusters/" + cluster + "/services/" + r.text("name") + "/health?region=" + region
	case "aws_lambda_function":
		return base + "lambda/home?region=" + region + "#/functions/" + r.text("function_name")
	case "aws_instance":
		return base + "ec2/home?region=" + region + "#InstanceDetails:instanceId=" + r.text("id")
	case "aws_db_instance":
		return base + "rds/home?region=" + region + "#database:id=" + r.text("identifier") + ";is-cluster=false"
	case "aws_lb_target_group":
		return base + "ec2/home?region=" + region + "#TargetGroup:targetGroupArn=" + r.text("arn")
	case "aws_cloudfront_distribution":
		return "https://us-east-1.console.aws.amazon.com/cloudfront/v4/home#/distributions/" + r.text("id")
	}
	return ""
}

// Answers asks an address until somebody answers. A new name takes a minute to be known, and a new load balancer another
// one to find its targets, so neither of those is a failure at first.
func Answers(ctx context.Context, address string, wait time.Duration) (string, error) {
	ctx, cancel := context.WithTimeout(ctx, wait)
	defer cancel()
	if !strings.Contains(address, "://") {
		address = "http://" + address
	}
	client := &http.Client{Timeout: 15 * time.Second}
	last := ""
	for {
		request, err := http.NewRequestWithContext(ctx, http.MethodGet, address, nil)
		if err != nil {
			return "", err
		}
		response, err := client.Do(request)
		if err == nil {
			start, _ := io.ReadAll(io.LimitReader(response.Body, 600))
			_ = response.Body.Close()
			if response.StatusCode < 500 {
				return response.Status, nil
			}
			last = response.Status + ": " + strings.TrimSpace(string(start))
		} else if ctx.Err() == nil {
			last = err.Error()
		}
		select {
		case <-ctx.Done():
			return "", fmt.Errorf("%s does not answer: %s", address, last)
		case <-time.After(5 * time.Second):
		}
	}
}
