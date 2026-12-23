// SPDX-License-Identifier: Apache-2.0

package cloud

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"sort"
	"strconv"
	"strings"
	"sync"
)

// Estimate is what the resources of a plan cost, from the plan itself and AWS's price list.
type Estimate struct {
	// Monthly is what they cost every month they exist, before any use. MonthlyMost is the same when everything that may
	// scale has scaled as far as it is allowed to.
	Monthly     float64 `json:"monthly"`
	MonthlyMost float64 `json:"monthly_most"`
	Costs       []Cost  `json:"costs"`
	// ByUse are the ones that cost something only when they are used, and what one unit of that is.
	ByUse []Cost `json:"by_use"`
	// NotPriced are the kinds of resource it knows no price for. They are said, because silence would read as "free".
	NotPriced []string `json:"not_priced"`
	// Problem says why there are no prices, when that is so.
	Problem string `json:"problem,omitempty"`
}

// Cost is one line of the bill.
type Cost struct {
	Address string `json:"address"`
	What    string `json:"what"`
	// Dollars is for a month, or for one Unit when that is set.
	Dollars float64 `json:"dollars"`
	Unit    string  `json:"unit,omitempty"`
}

// planned is a resource as it will be after the plan was applied.
type planned struct {
	Address string         `json:"address"`
	Mode    string         `json:"mode"`
	Type    string         `json:"type"`
	Name    string         `json:"name"`
	Values  map[string]any `json:"values"`
	// refers holds the addresses each argument was written with, for values that are known only afterwards.
	refers map[string][]string
}

// line is something with a price: how many units of it are paid for every month.
type line struct {
	what  string
	units float64
	item  Price
	// most is how many times that can be when it scales. Zero means once.
	most float64
	// unit makes it a price for use instead of a monthly one.
	unit string
}

// EstimatePlan prices the state a plan leads to. `document` is what `tofu show -json` says about it.
func EstimatePlan(ctx context.Context, prices *Prices, document []byte) Estimate {
	estimate := Estimate{Costs: []Cost{}, ByUse: []Cost{}, NotPriced: []string{}}
	resources, err := plannedResources(document)
	if err != nil {
		estimate.Problem = "the plan could not be read: " + err.Error()
		return estimate
	}
	type priced struct {
		address string
		line
		dollars float64
		err     error
	}
	var lines []*priced
	unknown := map[string]bool{}
	for _, one := range resources {
		found, known := linesOf(one, resources)
		if !known {
			unknown[one.Type] = true
		}
		for _, l := range found {
			lines = append(lines, &priced{address: one.Address, line: l})
		}
	}
	var group sync.WaitGroup
	gate := make(chan struct{}, 8)
	for _, l := range lines {
		group.Add(1)
		go func() {
			defer group.Done()
			gate <- struct{}{}
			defer func() { <-gate }()
			l.dollars, l.err = prices.Of(ctx, l.item)
		}()
	}
	group.Wait()
	for _, l := range lines {
		switch {
		case errors.Is(l.err, ErrNoPrice):
			unknown[l.what] = true
		case l.err != nil:
			estimate.Problem = Explain(l.err)
		case l.unit != "":
			estimate.ByUse = append(estimate.ByUse, Cost{Address: l.address, What: l.what, Dollars: l.dollars * l.units, Unit: l.unit})
		default:
			monthly := l.dollars * l.units
			estimate.Costs = append(estimate.Costs, Cost{Address: l.address, What: l.what, Dollars: round(monthly)})
			estimate.Monthly += monthly
			estimate.MonthlyMost += monthly * max(l.most, 1)
		}
	}
	estimate.Monthly, estimate.MonthlyMost = round(estimate.Monthly), round(estimate.MonthlyMost)
	for name := range unknown {
		estimate.NotPriced = append(estimate.NotPriced, name)
	}
	sort.Strings(estimate.NotPriced)
	sort.SliceStable(estimate.Costs, func(a, b int) bool { return estimate.Costs[a].Dollars > estimate.Costs[b].Dollars })
	return estimate
}

func plannedResources(document []byte) ([]planned, error) {
	type module struct {
		Resources []planned         `json:"resources"`
		Children  []json.RawMessage `json:"child_modules"`
	}
	type written struct {
		Resources []struct {
			Address     string                     `json:"address"`
			Expressions map[string]json.RawMessage `json:"expressions"`
		} `json:"resources"`
	}
	var plan struct {
		Planned struct {
			Root module `json:"root_module"`
		} `json:"planned_values"`
		Configuration struct {
			Root written `json:"root_module"`
		} `json:"configuration"`
	}
	if err := json.Unmarshal(document, &plan); err != nil {
		return nil, err
	}
	references := map[string]map[string][]string{}
	for _, one := range plan.Configuration.Root.Resources {
		references[one.Address] = map[string][]string{}
		for name, raw := range one.Expressions {
			var expression struct {
				References []string `json:"references"`
			}
			if json.Unmarshal(raw, &expression) == nil {
				references[one.Address][name] = expression.References
			}
		}
	}
	var all []planned
	var walk func(module) error
	walk = func(m module) error {
		for _, one := range m.Resources {
			if one.Mode == "managed" {
				one.refers = references[strings.SplitN(one.Address, "[", 2)[0]]
				all = append(all, one)
			}
		}
		for _, raw := range m.Children {
			var child module
			if err := json.Unmarshal(raw, &child); err != nil {
				return err
			}
			if err := walk(child); err != nil {
				return err
			}
		}
		return nil
	}
	return all, walk(plan.Planned.Root)
}

// ── reading values that may be text, a number, or missing ────────────────────

func (r planned) text(name string) string {
	switch value := r.Values[name].(type) {
	case string:
		return value
	case float64:
		return strconv.FormatFloat(value, 'f', -1, 64)
	}
	return ""
}

func (r planned) number(name string, otherwise float64) float64 {
	if value, err := strconv.ParseFloat(r.text(name), 64); err == nil {
		return value
	}
	return otherwise
}

func (r planned) yes(name string) bool { value, _ := r.Values[name].(bool); return value }

func (r planned) count(name string) int { value, _ := r.Values[name].([]any); return len(value) }

// block is the first nested block of that name.
func (r planned) block(name string) planned {
	if list, _ := r.Values[name].([]any); len(list) > 0 {
		if values, ok := list[0].(map[string]any); ok {
			return planned{Values: values}
		}
	}
	return planned{Values: map[string]any{}}
}

// target is the resource of that type an argument refers to, or the only one there is.
func (r planned) target(argument, kind string, all []planned) (planned, bool) {
	var ofKind []planned
	for _, one := range all {
		if one.Type != kind {
			continue
		}
		ofKind = append(ofKind, one)
		for _, address := range r.refers[argument] {
			if address == one.Address || strings.HasPrefix(address, one.Address+".") {
				return one, true
			}
		}
	}
	if len(ofKind) == 1 {
		return ofKind[0], true
	}
	return planned{}, false
}

// ── what each kind of resource is billed for ─────────────────────────────────

// free holds the beginnings of the types that cost nothing by themselves.
var free = []string{
	"aws_vpc_security_group", "aws_security_group", "aws_subnet", "aws_internet_gateway", "aws_egress_only", "aws_route_table", "aws_route",
	"aws_network_acl", "aws_default_", "aws_vpc_dhcp", "aws_iam_", "aws_ecs_cluster", "aws_ecs_task_definition", "aws_ecs_capacity", "aws_lb_listener",
	"aws_lb_target_group", "aws_alb_", "aws_appautoscaling_", "aws_autoscaling_policy", "aws_autoscaling_attachment", "aws_launch_template", "aws_acm_",
	"aws_cloudwatch_event_", "aws_scheduler_", "aws_cloudwatch_log_stream", "aws_cloudwatch_log_metric", "aws_db_subnet_group", "aws_db_parameter_group",
	"aws_db_option_group", "aws_rds_cluster_parameter", "aws_elasticache_subnet", "aws_elasticache_parameter", "aws_s3_bucket_", "aws_s3_object",
	"aws_ssm_", "aws_ecr_", "aws_cloudfront_origin", "aws_cloudfront_function", "aws_cloudfront_cache", "aws_cloudfront_response", "aws_lambda_permission",
	"aws_lambda_alias", "aws_lambda_event_source", "aws_lambda_layer", "aws_lambda_function_url", "aws_apigatewayv2_", "aws_api_gateway_", "aws_route53_record", "aws_budgets_", "aws_sns_", "aws_key_pair",
	"aws_eip_association", "aws_volume_attachment", "aws_secretsmanager_secret_version", "aws_secretsmanager_secret_policy", "aws_kms_alias", "aws_sqs_queue_",
	"aws_eks_addon", "aws_eks_access", "aws_efs_mount", "aws_efs_access", "aws_sagemaker_model", "aws_sagemaker_endpoint_", "aws_batch_", "aws_cognito_",
	"aws_service_discovery", "aws_vpn_", "aws_cloudwatch_log_resource", "aws_resourcegroups", "aws_servicecatalogappregistry",
	"random_", "tls_", "null_", "time_", "local_", "archive_", "terraform_", "http_", "docker_", "cloudinit_",
}

func linesOf(r planned, all []planned) (lines []line, known bool) {
	hours := func(what string, item Price, times float64) line {
		return line{what: what, item: item, units: times * hoursPerMonth}
	}
	use := func(what string, item Price, units float64, unit string) line {
		return line{what: what, item: item, units: units, unit: unit}
	}
	switch r.Type {
	case "aws_vpc":
		return nil, true
	case "aws_ecs_service", "aws_ecs_express_gateway_service":
		return containers(r, all), true
	case "aws_lb", "aws_alb":
		kind := nonEmpty(r.text("load_balancer_type"), "application")
		lines = append(lines, hours(kind+" load balancer", loadBalancer(kind), 1))
		// One of the two is written in the module. Once it was made, AWS fills in the other one as well.
		if zones := max(r.count("subnets"), r.count("subnet_mapping")); !r.yes("internal") {
			lines = append(lines, hours(fmt.Sprintf("%d public IPv4 addresses of the load balancer", max(zones, 2)), publicAddress, float64(max(zones, 2))))
		}
		return lines, true
	case "aws_nat_gateway":
		return []line{hours("NAT gateway", natGateway, 1), use("traffic through the NAT gateway", Price{Service: "AmazonEC2", Usage: "NatGateway-Bytes"}, 1, "GB")}, true
	case "aws_eip":
		return []line{hours("public IPv4 address", publicAddress, 1)}, true
	case "aws_instance":
		return append(machine(r.text("instance_type"), 1, r.block("root_block_device")), publicFor(r, "associate_public_ip_address", 1)...), true
	case "aws_autoscaling_group":
		template, _ := r.target("launch_template", "aws_launch_template", all)
		size := r.number("desired_capacity", r.number("min_size", 1))
		lines = machine(nonEmpty(template.text("instance_type"), "t4g.small"), size, planned{Values: map[string]any{}})
		return scaled(lines, r.number("max_size", size), size), true
	case "aws_ebs_volume":
		return []line{disk(nonEmpty(r.text("type"), "gp3"), r.number("size", 8))}, true
	case "aws_db_instance":
		return relational(r), true
	case "aws_rds_cluster":
		return []line{use("Aurora storage", Price{Service: "AmazonRDS", Usage: "Aurora:StorageUsage"}, 1, "GB and month")}, true
	case "aws_rds_cluster_instance":
		return aurora(r, all), true
	case "aws_elasticache_cluster":
		return []line{hours(r.text("node_type")+" cache", cache(nonEmpty(r.text("engine"), "redis"), r.text("node_type")), r.number("num_cache_nodes", 1))}, true
	case "aws_elasticache_replication_group":
		nodes := r.number("num_cache_clusters", r.number("num_node_groups", 1)*(1+r.number("replicas_per_node_group", 0)))
		return []line{hours(fmt.Sprintf("%g × %s cache", nodes, r.text("node_type")), cache(nonEmpty(r.text("engine"), "redis"), r.text("node_type")), nodes)}, true
	case "aws_eks_cluster":
		return []line{hours("Kubernetes control plane", kubernetes, 1)}, true
	case "aws_eks_node_group":
		kinds, _ := r.Values["instance_types"].([]any)
		kind := "t3.medium"
		if len(kinds) > 0 {
			kind, _ = kinds[0].(string)
		}
		sizes := r.block("scaling_config")
		size := sizes.number("desired_size", 1)
		return scaled(machine(kind, size, planned{Values: map[string]any{"volume_size": r.number("disk_size", 20)}}), sizes.number("max_size", size), size), true
	case "aws_secretsmanager_secret":
		return []line{{what: "secret", item: Price{Service: "AWSSecretsManager", Usage: "AWSSecretsManager-Secrets"}, units: 1}}, true
	case "aws_kms_key":
		return []line{{what: "encryption key", item: Price{Service: "awskms", Usage: "KMS-Keys"}, units: 1}}, true
	case "aws_route53_zone":
		return []line{{what: "hosted zone", item: Price{Service: "AmazonRoute53", Usage: "HostedZone", Global: true}, units: 1}}, true
	case "aws_cloudwatch_metric_alarm":
		return []line{{what: "alarm", item: Price{Service: "AmazonCloudWatch", Usage: "CW:AlarmMonitorUsage"}, units: 1}}, true
	case "aws_vpc_endpoint":
		if r.text("vpc_endpoint_type") != "Interface" {
			return nil, true
		}
		return []line{hours("private endpoint in "+strconv.Itoa(max(r.count("subnet_ids"), 1))+" zone(s)", Price{Service: "AmazonVPC", Usage: "VpcEndpoint-Hours"}, float64(max(r.count("subnet_ids"), 1)))}, true
	case "aws_opensearch_domain":
		nodes := r.block("cluster_config")
		kind := nonEmpty(nodes.text("instance_type"), "t3.small.search")
		return []line{hours(kind, Price{Service: "AmazonES", Usage: "ESInstance:" + strings.TrimSuffix(kind, ".search")}, nodes.number("instance_count", 1))}, true
	case "aws_msk_cluster":
		kind := r.block("broker_node_group_info").text("instance_type")
		return []line{hours(kind+" brokers", Price{Service: "AmazonMSK", Usage: strings.Replace(kind, "kafka.", "Kafka.", 1)}, r.number("number_of_broker_nodes", 2))}, true
	case "aws_sagemaker_endpoint_configuration":
		variant := r.block("production_variants")
		if kind := variant.text("instance_type"); kind != "" {
			return []line{hours(kind+" for the model", Price{Service: "AmazonSageMaker", Usage: "Host:" + kind}, variant.number("initial_instance_count", 1))}, true
		}
		return nil, true
	case "aws_wafv2_web_acl":
		lines = []line{{what: "firewall", item: Price{Service: "awswaf", Usage: "WebACLV2"}, units: 1}}
		if rules := r.count("rule"); rules > 0 {
			lines = append(lines, line{what: fmt.Sprintf("%d firewall rule(s)", rules), item: Price{Service: "awswaf", Usage: "RuleV2"}, units: float64(rules)})
		}
		return lines, true
	case "aws_lambda_function":
		usage := "Lambda-GB-Second"
		if list, _ := r.Values["architectures"].([]any); len(list) > 0 && list[0] == "arm64" {
			usage += "-ARM"
		}
		memory := r.number("memory_size", 128) / 1024
		return []line{use("while it runs", Price{Service: "AWSLambda", Usage: usage}, memory*3600, "hour of running")}, true
	case "aws_s3_bucket":
		return []line{use("files", Price{Service: "AmazonS3", Usage: "TimedStorage-ByteHrs"}, 1, "GB and month")}, true
	case "aws_cloudwatch_log_group":
		return []line{use("logs", Price{Service: "AmazonCloudWatch", Usage: "DataProcessing-Bytes"}, 1, "GB written")}, true
	case "aws_ecr_repository":
		return []line{use("images", Price{Service: "AmazonECR", Usage: "TimedStorage-ByteHrs"}, 1, "GB and month")}, true
	case "aws_efs_file_system":
		return []line{use("files", Price{Service: "AmazonEFS", Usage: "TimedStorage-ByteHrs"}, 1, "GB and month")}, true
	case "aws_dynamodb_table":
		if r.text("billing_mode") != "PAY_PER_REQUEST" {
			return nil, false
		}
		return []line{
			use("writes", Price{Service: "AmazonDynamoDB", Usage: "WriteRequestUnits"}, 1e6, "million"),
			use("reads", Price{Service: "AmazonDynamoDB", Usage: "ReadRequestUnits"}, 1e6, "million"),
		}, true
	case "aws_cloudfront_distribution":
		return []line{use("traffic beyond what is free every month", Price{Service: "AmazonCloudFront", Usage: "DataTransfer-Out-Bytes", Global: true, Match: map[string]string{"fromLocation": "United States"}}, 1, "GB")}, true
	case "aws_sqs_queue":
		return []line{use("requests", Price{Service: "AWSQueueService", Usage: "Requests-Tier1"}, 1e6, "million")}, true
	}
	for _, beginning := range free {
		if strings.HasPrefix(r.Type, beginning) {
			return nil, true
		}
	}
	return nil, false
}

// containers are the tasks of an ECS service. How big they are is written in its task definition.
func containers(r planned, all []planned) []line {
	size, architecture := r, ""
	if definition, ok := r.target("task_definition", "aws_ecs_task_definition", all); ok {
		size, architecture = definition, definition.block("runtime_platform").text("cpu_architecture")
	}
	cpu, memory := size.number("cpu", 256)/1024, size.number("memory", 512)/1024
	copies := r.number("desired_count", 1)
	most := copies
	for _, one := range all {
		if one.Type == "aws_appautoscaling_target" {
			if service, ok := one.target("resource_id", r.Type, all); ok && service.Address == r.Address {
				copies, most = max(copies, one.number("min_capacity", copies)), one.number("max_capacity", copies)
			}
		}
	}
	if limits := r.block("scaling_target"); limits.text("max_task_count") != "" {
		copies, most = limits.number("min_task_count", 1), limits.number("max_task_count", 1)
	}
	if r.text("launch_type") == "EC2" || copies == 0 && most == 0 {
		return nil
	}
	name := "ARM"
	if !strings.EqualFold(architecture, "ARM64") {
		name = "x86"
	}
	units := max(copies, 1) * hoursPerMonth
	lines := []line{
		{what: fmt.Sprintf("%g × %g vCPU, %s", max(copies, 1), cpu, name), item: fargate(architecture, "vCPU-Hours:perCPU"), units: units * cpu},
		{what: fmt.Sprintf("%g × %g GB of memory", max(copies, 1), memory), item: fargate(architecture, "GB-Hours"), units: units * memory},
	}
	lines = append(lines, publicFor(r.block("network_configuration"), "assign_public_ip", max(copies, 1))...)
	if r.Type == "aws_ecs_express_gateway_service" {
		lines = append(lines, line{what: "its load balancer", item: loadBalancer("application"), units: hoursPerMonth},
			line{what: "2 public IPv4 addresses of the load balancer", item: publicAddress, units: 2 * hoursPerMonth})
	}
	return scaled(lines, most, max(copies, 1))
}

func scaled(lines []line, most, now float64) []line {
	for at := range lines {
		if now > 0 && most > now {
			lines[at].most = most / now
		}
	}
	return lines
}

func publicFor(r planned, argument string, copies float64) []line {
	if !r.yes(argument) {
		return nil
	}
	return []line{{what: "public IPv4 address", item: publicAddress, units: copies * hoursPerMonth}}
}

func machine(kind string, copies float64, root planned) []line {
	volume := disk(nonEmpty(root.text("volume_type"), "gp3"), root.number("volume_size", 8))
	volume.units *= copies
	return []line{{what: fmt.Sprintf("%g × %s", copies, kind), item: virtualMachine(kind), units: copies * hoursPerMonth}, volume}
}

func disk(kind string, size float64) line {
	return line{what: fmt.Sprintf("%g GB disk", size), item: Price{Service: "AmazonEC2", Usage: "EBS:VolumeUsage." + kind}, units: size}
}

func relational(r planned) []line {
	engine, class, twoZones := r.text("engine"), r.text("instance_class"), r.yes("multi_az")
	where, storage := "one zone", "RDS:"
	if twoZones {
		where, storage = "two zones", "RDS:Multi-AZ-"
	}
	kind := map[string]string{"gp3": "GP3-Storage", "io1": "PIOPS-Storage", "io2": "PIOPS-Storage-IO2"}[r.text("storage_type")]
	size := r.number("allocated_storage", 20)
	return append([]line{
		{what: fmt.Sprintf("%s database, %s, %s", engine, class, where), item: database(engine, class, twoZones), units: hoursPerMonth},
		{what: fmt.Sprintf("%g GB of database storage", size), units: size,
			item: Price{Service: "AmazonRDS", Usage: storage + nonEmpty(kind, "GP2-Storage"), Match: map[string]string{"databaseEngine": engines[engine]}}},
	}, publicFor(r, "publicly_accessible", 1)...)
}

func aurora(r planned, all []planned) []line {
	class, engine := r.text("instance_class"), r.text("engine")
	cluster, ok := r.target("cluster_identifier", "aws_rds_cluster", all)
	if ok {
		engine = nonEmpty(engine, cluster.text("engine"))
	}
	if class != "db.serverless" {
		return []line{{what: engine + ", " + class, item: database(engine, class, false), units: hoursPerMonth}}
	}
	limits := cluster.block("serverlessv2_scaling_configuration")
	least, most := limits.number("min_capacity", 0.5), limits.number("max_capacity", 1)
	item := Price{Service: "AmazonRDS", Usage: "Aurora:ServerlessV2Usage", Match: map[string]string{"databaseEngine": engines[engine]}}
	if least == 0 {
		return []line{{what: engine + ", which sleeps when nobody uses it", item: item, units: 1, unit: "capacity unit and hour"}}
	}
	return scaled([]line{{what: fmt.Sprintf("%s, at least %g capacity units", engine, least), item: item, units: least * hoursPerMonth}}, most, least)
}

func nonEmpty(first, second string) string {
	if first != "" {
		return first
	}
	return second
}
