"""Event hooks for Payment Request Form.

Phase 2 of the configurable PRF authorization rewrite (2026-06-19, Jithin).
Schema landed in Phase 1 (ed4d7e3); this module ships the resolver that
populates the new fields.

Hook wiring (see hooks.py):
    Payment Request Form -> before_save -> resolve_approval_chain

The resolver:
  1. Pulls active rules (is_active=1, valid_from/to in range).
  2. Sorts by priority asc, then creation asc.
  3. For each rule, evaluates conditions against the PRF (AND of all).
  4. First match wins — stamps custom_approval_rule + custom_approval_chain.
  5. If NO rule matches, leaves the fields blank — existing role-based
     workflow continues to gate the PRF. Zero breakage by design.

Amount canon: always company currency, read from total_outstanding_amount.
"""
import json
import frappe
from frappe import _
from frappe.utils import getdate, flt


# ── Public hook ──
def resolve_approval_chain(doc, method=None):
    """before_save hook — match PRF against active PRF Approval Rules and
    stamp the resolved chain. Idempotent.

    Empty-chain behavior is per-rule (PRF Approval Rule.on_empty_chain):
        Fall Through — clear all stamped fields; existing role-based
                       workflow takes over (the SAFE default).
        Auto-Approve — stamp the rule, leave chain empty,
                       current_level=0; Phase 3 workflow gate reads
                       level=0 as 'no approval needed, route to Released'.
        Throw Error  — frappe.throw with config guidance.

    Self-approval handling is per-rule (PRF Approval Rule.allow_self_approval):
        unchecked (default) — owner==approver levels are skipped, chain
                              renumbered.
        checked             — owner CAN be in own approval chain
                              (preserves L2/L3 gates).
    """
    rule = _find_matching_rule(doc)
    if not rule:
        _clear_chain_fields(doc)
        return

    chain = _build_chain(rule, doc)
    if not chain:
        _handle_empty_chain(doc, rule)
        return

    doc.custom_approval_rule = rule.name
    doc.custom_approval_chain = json.dumps(chain, default=str)
    doc.custom_current_approval_level = _first_unsigned_level(chain)


def _clear_chain_fields(doc):
    doc.custom_approval_rule = None
    doc.custom_approval_chain = None
    doc.custom_current_approval_level = 0


def _handle_empty_chain(doc, rule):
    """Apply per-rule on_empty_chain policy."""
    policy = (rule.get("on_empty_chain") or "Fall Through").strip()

    if policy == "Throw Error":
        frappe.throw(
            _(
                "PRF Approval Rule '{0}' matched this PRF but the chain "
                "resolved to empty (all levels skipped by self-approval "
                "or min-amount filters). Extend the chain or change the "
                "rule's 'On Empty Chain' policy."
            ).format(rule.rule_name)
        )
    elif policy == "Auto-Approve":
        # Stamp rule + empty chain. Resolver advances workflow_state
        # directly from Draft → Authorised so Finance picks up immediately.
        doc.custom_approval_rule = rule.name
        doc.custom_approval_chain = json.dumps([], default=str)
        doc.custom_current_approval_level = 0
        if doc.get("workflow_state") in (None, "", "Draft"):
            doc.workflow_state = "Authorised"
    else:
        # 'Fall Through' (default) — silent: existing role-based
        # workflow takes over. No fields stamped.
        _clear_chain_fields(doc)


# ── Phase 3: Workflow chain gate ──
# Runs as a `validate` hook (NOT before_save — the resolver above runs
# at before_save AND must complete before the gate fires, otherwise
# the gate would see stale chain data on the first save with a new
# rule). Frappe lifecycle: before_save → validate → before_submit.
#
# Mapping chain level → workflow transition:
#   L1 = Draft → Authorised        (Jithin's "dept head authorize" ask)
#   L2 = Authorised → Approved L1  (optional secondary pre-Finance)
#   L3 = Approved L1 → Approved L2 (rarely used at this layer)
# Finance Manager / GM / Finance Controller gates above stay as-is.
def validate_workflow_actor(doc, method=None):
    """Block workflow state transitions when the current session user
    isn't the resolved chain approver for that level.

    Skipped entirely when:
      - No chain stamped (Fall Through rule or no rule matched)
      - State isn't changing on this save (e.g. plain edit of Draft)
      - Administrator is the actor (always allowed for ops/recovery)
    """
    if frappe.session.user == "Administrator":
        return
    if not doc.get("custom_approval_chain"):
        return  # no chain → existing role gate handles it

    # What state is this save trying to move to?
    new_state = doc.get("workflow_state")
    old_state = (
        frappe.db.get_value("Payment Request Form", doc.name, "workflow_state")
        if (doc.name and not doc.is_new())
        else None
    )
    if new_state == old_state:
        return  # nothing changed — let other hooks decide

    target_level = _workflow_state_to_chain_level(new_state)
    if target_level is None:
        return  # transition not chain-gated (Release / Reject / Hold etc.)

    chain = json.loads(doc.custom_approval_chain or "[]")
    entry = next((e for e in chain if int(e.get("level") or 0) == target_level), None)
    if not entry:
        return  # chain doesn't define this level — no override

    actor = frappe.session.user
    if not _entry_allows(entry, actor):
        expected = entry.get("user") if entry.get("type") == "User" else f"members of role '{entry.get('role')}'"
        frappe.throw(
            _(
                "You are not the resolved L{lvl} approver for this PRF "
                "(matched rule '{rule}'). Expected: {expected}. "
                "Got: {actor}."
            ).format(
                lvl=target_level,
                rule=doc.get("custom_approval_rule") or "?",
                expected=expected,
                actor=actor,
            ),
            frappe.PermissionError,
        )

    # Stamp this level as signed so the chain reflects history.
    from frappe.utils import now_datetime
    entry["signed_on"] = str(now_datetime())
    entry["signed_by"] = actor
    doc.custom_approval_chain = json.dumps(chain, default=str)
    doc.custom_current_approval_level = _first_unsigned_level(chain)


_STATE_TO_CHAIN_LEVEL = {
    "Authorised": 1,           # chain L1 signs to authorize
    "Approved Level 1": 2,     # chain L2 signs to advance
    "Approved Level 2": 3,     # chain L3 signs to advance
}


def _workflow_state_to_chain_level(state):
    return _STATE_TO_CHAIN_LEVEL.get(state)


def _entry_allows(entry, user):
    if entry.get("type") == "User":
        return entry.get("user") == user
    if entry.get("type") == "Role":
        return entry.get("role") in frappe.get_roles(user)
    return False


# ── Whitelisted preview for the rule's "Test against a PRF" button ──
@frappe.whitelist()
def preview_resolved_chain(prf_name):
    doc = frappe.get_doc("Payment Request Form", prf_name)
    rule = _find_matching_rule(doc)
    if not rule:
        return {"matched_rule": None, "chain": [], "reason": "No active rule matched."}
    chain = _build_chain(rule, doc)
    return {
        "matched_rule": rule.name,
        "rule_name": rule.rule_name,
        "priority": rule.priority,
        "chain": chain,
        "current_level": _first_unsigned_level(chain),
        "prf_amount": flt(doc.get("total_outstanding_amount") or 0),
        "prf_company": doc.get("company"),
        "prf_payment_type": doc.get("payment_type"),
        "prf_party_type": doc.get("party_type"),
        "prf_owner": doc.get("owner"),
    }


# ── Rule matching ──
def _find_matching_rule(doc):
    """Returns the highest-priority active rule that matches the PRF, or None."""
    today = getdate()
    rules = frappe.get_all(
        "PRF Approval Rule",
        filters={"is_active": 1},
        fields=["name"],
        order_by="priority asc, creation asc",
    )
    for r in rules:
        rule = frappe.get_doc("PRF Approval Rule", r.name)
        if _rule_matches(rule, doc, today):
            return rule
    return None


def _rule_matches(rule, doc, today):
    # Date band
    if rule.valid_from and today < getdate(rule.valid_from):
        return False
    if rule.valid_to and today > getdate(rule.valid_to):
        return False

    # Company
    if rule.company and rule.company != doc.get("company"):
        return False

    # Payment type
    if rule.payment_type and rule.payment_type != doc.get("payment_type"):
        return False

    # Party type
    if rule.party_type and rule.party_type != doc.get("party_type"):
        return False

    # Requesting department — the Department selected on the PRF; when it is
    # blank, the PRF owner's Employee.department. Then walk up
    # parent_department to handle sub-departments.
    # #0620 (Jithin): Logistics PRFs are raised by Accounts staff with
    # Department = Logistics, so matching only the owner's department never
    # matched a "Logistics -> Logistics Manager" rule.
    if rule.requesting_department:
        owner_dept = doc.get("department") or _resolve_owner_department(doc)
        if not owner_dept:
            return False
        if not _is_descendant_of(owner_dept, rule.requesting_department):
            return False

    # Amount band — always in company currency (total_outstanding_amount)
    amt = flt(doc.get("total_outstanding_amount") or 0)
    if rule.amount_from and amt < flt(rule.amount_from):
        return False
    if rule.amount_to and amt > flt(rule.amount_to):
        return False

    return True


# ── Chain building ──
def _build_chain(rule, doc):
    """Build the JSON chain from the rule's approval_chain child rows.
    Filtering (in order applied per level):
      - Skip levels whose min_amount_for_level > PRF amount.
      - Skip levels where owner == approver_user UNLESS rule's
        allow_self_approval is checked.
    """
    amt = flt(doc.get("total_outstanding_amount") or 0)
    requester = doc.get("owner")
    allow_self = bool(int(rule.get("allow_self_approval") or 0))
    out = []
    for row in sorted(rule.approval_chain, key=lambda r: int(r.level or 0)):
        min_amt = flt(row.min_amount_for_level or 0)
        if min_amt and amt < min_amt:
            continue

        if row.approver_type == "User":
            if (not allow_self) and row.approver_user == requester:
                continue  # self-approval skip (per-rule opt-out)
            out.append(
                {
                    "level": int(row.level),
                    "type": "User",
                    "user": row.approver_user,
                    "signed_on": None,
                    "signed_by": None,
                }
            )
        elif row.approver_type == "Role":
            out.append(
                {
                    "level": int(row.level),
                    "type": "Role",
                    "role": row.approver_role,
                    "signed_on": None,
                    "signed_by": None,
                }
            )

    # Re-number levels 1..N (since some may have been skipped)
    for i, entry in enumerate(out, start=1):
        entry["level"] = i
    return out


def _first_unsigned_level(chain):
    for entry in chain:
        if not entry.get("signed_on"):
            return int(entry["level"])
    return 0  # fully signed


# ── Helpers ──
def _resolve_owner_department(doc):
    owner = doc.get("owner")
    if not owner:
        return None
    # Prefer Employee.department; fall back to User.department.
    dept = frappe.db.get_value("Employee", {"user_id": owner}, "department")
    if dept:
        return dept
    # User has no department column on this site; guard so a rule with a
    # requesting department does not crash on an owner without an Employee.
    if frappe.db.has_column("User", "department"):
        return frappe.db.get_value("User", owner, "department")
    return None


_DEPT_ANCESTRY_GUARD = 16  # cycle protection


def _is_descendant_of(dept, ancestor):
    """Walk parent_department chain from dept; return True if ancestor is on the path."""
    if dept == ancestor:
        return True
    seen = set()
    cur = dept
    depth = 0
    while cur and depth < _DEPT_ANCESTRY_GUARD:
        if cur in seen:
            return False
        seen.add(cur)
        parent = frappe.db.get_value("Department", cur, "parent_department")
        if parent == ancestor:
            return True
        cur = parent
        depth += 1
    return False
