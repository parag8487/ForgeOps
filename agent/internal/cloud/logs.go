// SPDX-License-Identifier: Apache-2.0

package cloud

import (
	"context"
	"errors"
	"fmt"
	"sort"
	"strings"
	"time"

	"github.com/aws/aws-sdk-go-v2/aws"
	"github.com/aws/aws-sdk-go-v2/service/cloudwatchlogs"
	cwltypes "github.com/aws/aws-sdk-go-v2/service/cloudwatchlogs/types"
	"github.com/aws/aws-sdk-go-v2/service/ecs"
	ecstypes "github.com/aws/aws-sdk-go-v2/service/ecs/types"
)

// streamsOf says for each container of a service in which log group it writes, and what its streams begin with.
func streamsOf(ctx context.Context, client *ecs.Client, service ecstypes.Service) map[string][2]string {
	streams := map[string][2]string{}
	definition, err := client.DescribeTaskDefinition(ctx, &ecs.DescribeTaskDefinitionInput{TaskDefinition: service.TaskDefinition})
	if err != nil {
		return streams
	}
	for _, container := range definition.TaskDefinition.ContainerDefinitions {
		if logs := container.LogConfiguration; logs != nil && logs.LogDriver == ecstypes.LogDriverAwslogs {
			streams[aws.ToString(container.Name)] = [2]string{logs.Options["awslogs-group"], logs.Options["awslogs-stream-prefix"]}
		}
	}
	return streams
}

// writes are the types whose log `Logs` can read.
var writes = map[string]bool{"aws_ecs_service": true, "aws_ecs_express_gateway_service": true, "aws_lambda_function": true}

// Logs returns what a part has written lately, the newest at the end.
func Logs(ctx context.Context, cfg aws.Config, state []byte, address string, lines int) (string, error) {
	resources, err := StateResources(state)
	if err != nil {
		return "", err
	}
	for _, one := range resources {
		if one.Address != address {
			continue
		}
		var places []logPlace // several containers of a task mostly write into one group, each under a name of its own
		switch one.Type {
		case "aws_ecs_service", "aws_ecs_express_gateway_service":
			client := ecs.NewFromConfig(cfg)
			answer, err := client.DescribeServices(ctx, &ecs.DescribeServicesInput{Cluster: aws.String(clusterOf(one)), Services: []string{serviceOf(one)}})
			if err != nil {
				return "", err
			}
			for _, service := range answer.Services {
				for container, where := range streamsOf(ctx, client, service) {
					places = append(places, logPlace{where[0], strings.TrimSuffix(where[1]+"/"+container, "/")})
				}
			}
		case "aws_lambda_function":
			places = append(places, logPlace{group: nonEmpty(one.block("logging_config").text("log_group"), "/aws/lambda/"+one.text("function_name"))})
		}
		if len(places) == 0 {
			return "", fmt.Errorf("%s writes no log that can be read here", address)
		}
		return newest(ctx, cfg, places, lines)
	}
	return "", errors.New("there is no such part in this environment any more")
}

// LogsOf returns what each of these parts has written lately, by its name. A part that wrote nothing is left out.
func LogsOf(ctx context.Context, cfg aws.Config, state []byte, parts []Part, lines int) map[string]string {
	said := map[string]string{}
	for _, part := range parts {
		if !part.HasLog {
			continue
		}
		if text, err := Logs(ctx, cfg, state, part.Address, lines); err == nil && strings.TrimSpace(text) != "" {
			said[part.Name] = text
		}
	}
	return said
}

// logPlace is a log group, and what the names of the streams in it begin with.
type logPlace struct{ group, prefix string }

// newest reads the end of some logs. AWS only reads from an earlier moment onwards, so it begins with the last minutes and
// goes back further until there is enough.
func newest(ctx context.Context, cfg aws.Config, places []logPlace, lines int) (string, error) {
	client, events := cloudwatchlogs.NewFromConfig(cfg), []cwltypes.FilteredLogEvent{}
	for _, place := range places {
		group, prefix := place.group, place.prefix
		var best []cwltypes.FilteredLogEvent
		for _, back := range []time.Duration{3 * time.Minute, time.Hour, 7 * 24 * time.Hour} {
			input := &cloudwatchlogs.FilterLogEventsInput{LogGroupName: aws.String(group), StartTime: aws.Int64(time.Now().Add(-back).UnixMilli())}
			if prefix != "" {
				input.LogStreamNamePrefix = aws.String(prefix)
			}
			var found []cwltypes.FilteredLogEvent
			pages := cloudwatchlogs.NewFilterLogEventsPaginator(client, input)
			for page := 0; pages.HasMorePages() && page < 8; page++ {
				answer, err := pages.NextPage(ctx)
				if has(err, "ResourceNotFoundException") {
					break
				}
				if err != nil {
					return "", err
				}
				found = append(found, answer.Events...)
			}
			if pages.HasMorePages() && len(best) > 0 {
				break // so much was written that the end was not reached. What the shorter time gave is newer
			}
			if best = found; len(best) >= lines {
				break
			}
		}
		events = append(events, best...)
	}
	sort.SliceStable(events, func(a, b int) bool { return aws.ToInt64(events[a].Timestamp) < aws.ToInt64(events[b].Timestamp) })
	var text []string
	for _, event := range events[max(len(events)-lines, 0):] {
		text = append(text, time.UnixMilli(aws.ToInt64(event.Timestamp)).UTC().Format("2006-01-02 15:04:05")+"  "+strings.TrimRight(aws.ToString(event.Message), "\r\n"))
	}
	return strings.Join(text, "\n"), nil
}
