# policies/agent/added.rego: the rules an organisation wrote itself, on the Policies page.
#
# Each of them is a module with a package of its own below `forgeops.rules`, which the backend loads into OPA. One OPA
# server answers for every organisation, so `input.rules` says which of them this question is about:
# `[{"id": "r1f0a", "name": "No deployments on Friday"}]`.
#
# The agent is never told about them. It holds ForgeOps' own rules, and checks those a second time.
#
# A rule can only make a decision stricter: "allow" means that it has nothing against it. One that gives no answer, or
# another answer than these four, permits nothing.
package forgeops.governance.added

import rego.v1

default deny_reason := ""

deny_reason := concat("; ", sort(unanswered | refusals)) if count(unanswered | refusals) > 0

default require_approval := false

require_approval if count(approvals) > 0

verdict(rule) := data.forgeops.rules[rule.id].decision

answered(rule) if verdict(rule) in {"allow", "deny", "require_approval", "require_second_person"}

unanswered contains sprintf("the rule %q gives no answer", [rule.name]) if {
	some rule in input.rules
	not answered(rule)
}

refusals contains why(rule) if {
	some rule in input.rules
	verdict(rule) == "deny"
}

approvals contains why(rule) if {
	some rule in input.rules
	verdict(rule) in {"require_approval", "require_second_person"}
}

# Somebody else than the one who asks has to agree.
default require_second_person := false

require_second_person if {
	some rule in input.rules
	verdict(rule) == "require_second_person"
}

why(rule) := sprintf("%s: %s", [rule.name, reason]) if {
	reason := data.forgeops.rules[rule.id].reason
	is_string(reason)
	reason != ""
} else := rule.name
