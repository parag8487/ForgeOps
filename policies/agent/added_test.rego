# The rules of an organisation in a decision: only the ones it is asked about, and only ever stricter.
package forgeops.governance.added_test

import rego.v1

import data.forgeops.governance

calm := {
	"operation": "deploy.docker",
	"now_rfc3339": "2026-12-23T10:00:00Z",
	"environment": "staging",
	"change_items": [],
	"project": {},
}

asked(rules) := object.union(calm, {"rules": rules})

friday := {"id": "r1", "name": "Quiet Fridays"}

decided(rules, loaded) := d if {
	d := governance.decision with input as asked(rules) with data.forgeops.rules as loaded
}

test_a_rule_refuses_with_its_name_and_reason if {
	d := decided([friday], {"r1": {"decision": "deny", "reason": "nobody is there"}})
	d == {"result": "deny", "reason": "Quiet Fridays: nobody is there", "rule": "rules.refused"}
}

test_a_rule_asks_for_an_approval if {
	d := decided([friday], {"r1": {"decision": "require_approval"}})
	d == {"result": "require_approval", "reason": "Quiet Fridays", "rule": "rules.approval"}
}

test_a_rule_asks_for_a_second_person if {
	rules := [friday, {"id": "r2", "name": "Two people"}]
	d := decided(rules, {
		"r1": {"decision": "require_approval"},
		"r2": {"decision": "require_second_person", "reason": "it is production"},
	})
	d == {
		"result": "require_approval",
		"reason": "Quiet Fridays; Two people: it is production",
		"rule": "rules.second_person",
	}
}

test_a_rule_that_asks_is_named_before_forgeops_own if {
	d := governance.decision with input as object.union(asked([friday]), {"environment": "prod"})
		with data.forgeops.rules as {"r1": {"decision": "require_approval"}}
	d.rule == "rules.approval"
	d.reason == "Quiet Fridays; environment is \"prod\""
}

test_a_rule_with_nothing_against_it_changes_nothing if {
	d := decided([friday], {"r1": {"decision": "allow"}})
	d == governance.decision with input as calm
	d.result == "allow"
}

test_no_rule_can_permit_what_forgeops_refuses if {
	blocked := object.union(asked([friday]), {"project": {"protected_globs": ["**/go.mod"]}, "change_items": [{
		"file_path": "go.mod",
		"action": "modify",
	}]})
	d := governance.decision with input as blocked with data.forgeops.rules as {"r1": {"decision": "allow"}}
	d.result == "deny"
	d.rule == "paths.protected_path"
}

test_no_rule_can_waive_an_approval if {
	d := governance.decision with input as object.union(asked([friday]), {"environment": "prod"})
		with data.forgeops.rules as {"r1": {"decision": "allow"}}
	d.result == "require_approval"
	d.rule == "approval.required"
}

test_a_rule_that_is_not_there_permits_nothing if {
	d := decided([friday], {})
	d == {"result": "deny", "reason": "the rule \"Quiet Fridays\" gives no answer", "rule": "rules.no_answer"}
}

test_an_answer_nobody_knows_permits_nothing if {
	d := decided([friday], {"r1": {"decision": "maybe"}})
	d.rule == "rules.no_answer"
}

test_the_strictest_of_several_wins_and_all_are_named if {
	rules := [friday, {"id": "r2", "name": "Two people"}, {"id": "r3", "name": "Freeze"}]
	d := decided(rules, {
		"r1": {"decision": "deny"},
		"r2": {"decision": "require_approval"},
		"r3": {"decision": "deny", "reason": "until January"},
	})
	d.result == "deny"
	d.reason == "Freeze: until January; Quiet Fridays"
}

test_somebody_elses_rule_is_not_asked if {
	d := decided([friday], {"r1": {"decision": "allow"}, "r9": {"decision": "deny"}})
	d.result == "allow"
}

test_the_documentation_exemption_does_not_waive_a_rule if {
	readme := object.union(asked([friday]), {
		"environment": "prod",
		"project": {"auto_approve_readme_only": true},
		"change_items": [{"file_path": "README.md", "action": "modify"}],
	})
	d := governance.decision with input as readme with data.forgeops.rules as {"r1": {"decision": "require_approval"}}
	d.result == "require_approval"
	d.reason == "Quiet Fridays"
	other := governance.decision with input as readme with data.forgeops.rules as {"r1": {"decision": "allow"}}
	other.rule == "exemption.readme_only"
}

test_a_question_without_rules_is_what_it_always_was if {
	d := governance.decision with input as calm
	d == {"result": "allow", "reason": "", "rule": "governance.allow"}
}
