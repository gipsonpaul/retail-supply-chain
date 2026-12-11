package retail.refund

import rego.v1

default allow := false
default hitl := false

read_actions := {"read_order", "check_inventory", "check_return_eligibility"}

allow if input.action in read_actions

# auto-refund up to $50
allow if {
	input.action == "request_refund"
	input.amount > 0
	input.amount <= 50
}

# above $50 must go to a human
hitl if {
	input.action == "request_refund"
	input.amount > 50
}

# only an approver (supervisor) or an admin can approve
allow if {
	input.action == "approve_refund"
	input.role in {"supervisor", "admin"}
	input.supervisor_hitl == true
}

# only an admin can import or add customer, order and stock data
allow if {
	input.action == "manage_data"
	input.role == "admin"
}
