// SPDX-License-Identifier: Apache-2.0
import type { DeploymentReport } from "./DeploymentResult";

/** What becomes of one resource when a plan is carried out. */
export interface PlannedAction {
  address: string;
  type: string;
  action: "create" | "update" | "replace" | "delete";
  /** The settings that differ. Their values stay on the user's computer: some are secret. */
  changes?: string[];
}

export interface Cost {
  address: string;
  what: string;
  dollars: number;
  unit?: string;
}

export interface Estimate {
  monthly: number;
  /** The same when everything that may scale has scaled as far as it may. */
  monthly_most: number;
  costs: Cost[] | null;
  by_use: Cost[] | null;
  not_priced: string[] | null;
  problem?: string;
}

/** What the agent reports of infrastructure: what would happen, and later what came of it. */
export interface InfrastructureReport extends DeploymentReport {
  plan_digest?: string;
  plan_had_changes?: boolean;
  actions?: PlannedAction[];
  changed_values?: string[];
  estimate?: Estimate;
  monthly_now?: number;
  destroys?: boolean;
  resource_count?: number;
  region?: string;
  outputs?: Record<string, string>;
}

/** Statuses in which a deployment is still on its way. `planned` waits for its user and changes only through them. */
export const ON_ITS_WAY: readonly string[] = ["planning", "applying"];
export const NOT_ENDED: readonly string[] = [...ON_ITS_WAY, "planned", "pending_approval"];

export interface State {
  label: string;
  variant: "outline" | "success" | "destructive" | "warning";
}

/** What a deployment's status means to somebody who does not know the word for it. */
export function stateOf(status: string, removes = false): State {
  switch (status) {
    case "planning":
      return { label: "Being worked out", variant: "outline" };
    case "planned":
      return { label: "Waits for your yes", variant: "warning" };
    case "pending_approval":
      return { label: "Waits for a confirmation", variant: "warning" };
    case "applying":
      return { label: removes ? "Being taken down" : "Being delivered", variant: "outline" };
    case "applied":
      return removes
        ? { label: "Taken down", variant: "outline" }
        : { label: "Runs", variant: "success" };
    case "degraded":
      return { label: "Delivered, and does not run", variant: "warning" };
    case "failed":
      return { label: "Failed", variant: "destructive" };
    case "discarded":
      return { label: "Replaced by a newer plan", variant: "outline" };
    default:
      return { label: status.replaceAll("_", " "), variant: "outline" };
  }
}

const THINGS: Record<string, string> = {
  aws_ecs_service: "container service",
  aws_ecs_task_definition: "container description",
  aws_ecs_cluster: "container cluster",
  aws_lb: "load balancer",
  aws_lb_target_group: "load balancer target",
  aws_db_instance: "database",
  aws_rds_cluster: "database cluster",
  aws_s3_bucket: "storage bucket",
  aws_cloudfront_distribution: "CloudFront distribution",
  aws_lambda_function: "function",
  aws_security_group: "firewall",
  aws_iam_role: "role",
  aws_iam_role_policy: "role's permissions",
  aws_cloudwatch_log_group: "log",
  aws_cloudwatch_metric_alarm: "alarm",
  aws_instance: "virtual machine",
  aws_autoscaling_group: "group of virtual machines",
  aws_ssm_parameter: "stored value",
  aws_acm_certificate: "certificate",
  aws_route53_record: "domain name",
};

/** `aws_ecs_service` as a person would say it. */
export function thing(type: string): string {
  return THINGS[type] ?? type.replace(/^(aws|google|azurerm)_/, "").replaceAll("_", " ");
}

/** Deleting one of these deletes what somebody has stored in it. */
const KEEPS_DATA =
  /^aws_(db_instance|rds_cluster|s3_bucket|dynamodb_table|efs_file_system|ebs_volume|elasticache_\w+|opensearch_domain|docdb_cluster|redshift_cluster)$/;

/** The resources whose contents would be gone. A replaced one is a new, empty one. */
export function losesData(actions: readonly PlannedAction[]): PlannedAction[] {
  return actions.filter(
    (one) => (one.action === "delete" || one.action === "replace") && KEEPS_DATA.test(one.type),
  );
}
