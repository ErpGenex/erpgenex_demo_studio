# Copyright (c) 2026, Omnexa and contributors
# License: MIT. See license.txt

"""Demo Quick Seed — dead-simple demo data for one company/branch/activity.

User picks Company → Branch → Activity and gets a small, clearly-marked
demo dataset (``DEMO-`` prefixed masters) plus the activity's isolated
warehouses / cost center / COA accounts via ``provision_activity_scope``.

Everything created here is purgeable: ``purge_demo_data`` deletes every
master whose display name starts with ``DEMO-`` inside the chosen scope.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import cint

_DEMO_PREFIX = "DEMO-"


def _require_demo_admin():
	if frappe.session.user != "Administrator" and "System Manager" not in frappe.get_roles():
		frappe.throw(_("Only System Managers can manage demo data."), frappe.PermissionError)


# ---------------------------------------------------------------------------
# Options for the three dropdowns
# ---------------------------------------------------------------------------

@frappe.whitelist()
def get_scope_options() -> dict:
	"""Companies → branches → activities (activities scoped to each branch)."""
	_require_demo_admin()
	companies = frappe.get_all(
		"Company", filters={"status": ["!=", "Deleted"]}, pluck="name", order_by="name asc"
	)
	branches = frappe.get_all(
		"Branch",
		filters={"status": "Active"},
		fields=["name", "branch_name", "company"],
		order_by="company asc, branch_name asc",
	)
	branches_by_company: dict[str, list] = {}
	for b in branches:
		branches_by_company.setdefault(b.company, []).append(
			{"name": b.name, "label": b.branch_name or b.name}
		)

	# activities per branch from Branch Activity (dynamic + system)
	activities_by_branch: dict[str, list] = {}
	for ba in frappe.get_all(
		"Branch Activity",
		filters={"status": "Active"},
		fields=["branch", "activity"],
	):
		label = frappe.db.get_value(
			"Activity", ba.activity, "activity_name_en"
		) or ba.activity
		activities_by_branch.setdefault(ba.branch, []).append(
			{"name": ba.activity, "label": label}
		)
	for rows in activities_by_branch.values():
		rows.sort(key=lambda r: r["label"])

	return {
		"companies": companies,
		"branches_by_company": branches_by_company,
		"activities_by_branch": activities_by_branch,
	}


# ---------------------------------------------------------------------------
# Seed
# ---------------------------------------------------------------------------

_CUSTOMERS = [
	("Walk-in Customer", "عميل نقدي"),
	("Al Noor Trading", "شركة النور للتجارة"),
	("Delta Projects", "مشاريع الدلتا"),
	("Cairo Homes", "منازل القاهرة"),
	("Sahel Developments", "تنمية الساحل"),
]

_SUPPLIERS = [
	("National Marble Co.", "الرخام الوطني"),
	("Delta Chemicals", "كيماويات الدلتا"),
	("Eastern Tools", "عدة الشرق"),
]

_ITEMS = [
	("CARRARA-BLOCK", "Carrara Bianco Block", "بلوك كيرارا", "Raw Material"),
	("CALACATTA-SLAB", "Calacatta Gold Slab", "لوح كالاكاتا", "Raw Material"),
	("NERO-MARQUINA-TILE", "Nero Marquina Tile", "بلاط نيرو ماركينا", "Traditional Product"),
	("MARBLE-SEALER-5L", "Marble Sealer 5L", "سيراميك سيلر", "Consumable"),
	("DIAMOND-BLADE-14", "Diamond Blade 14in", "ديسك ماسي", "Consumable"),
]

_EMPLOYEES = [
	("Demo Sales Rep", "مندوب مبيعات تجريبي"),
	("Demo Warehouse Keeper", "أمين مخزن تجريبي"),
	("Demo Accountant", "محاسب تجريبي"),
]


def _demo_name(prefix: str, base: str, scope_key: str) -> str:
	"""DEMO-<scope>-<base> — unique per scope, purgeable by prefix."""
	return f"{_DEMO_PREFIX}{scope_key}-{base}"[:140]


def _exists_by_field(doctype: str, field: str, name: str) -> bool:
	return bool(frappe.db.exists(doctype, {field: name}))


def _scoped(doctype: str, **fields) -> dict:
	"""Keep only fields that exist as real columns (pre-migrate safety)."""
	return {k: v for k, v in fields.items() if frappe.db.has_column(doctype, k)}


@frappe.whitelist(methods=["POST"])
def seed_demo_data(company: str, branch: str, activity: str) -> dict:
	"""Create the demo masters for one company/branch/activity scope."""
	_require_demo_admin()
	for label, val, dt in (
		("company", company, "Company"),
		("branch", branch, "Branch"),
		("activity", activity, "Activity"),
	):
		if not val or not frappe.db.exists(dt, val):
			frappe.throw(_("Invalid {0}: {1}").format(label, val))

	branch_company = frappe.db.get_value("Branch", branch, "company")
	if branch_company and branch_company != company:
		frappe.throw(_("Branch {0} does not belong to company {1}.").format(branch, company))

	scope_key = f"{company}-{branch}-{activity}".replace(" ", "-")[:60]
	created: dict[str, list] = {"customers": [], "suppliers": [], "items": [], "employees": [], "errors": []}

	common = {"company": company, "branch": branch, "activity": activity}

	for en, ar in _CUSTOMERS:
		name = _demo_name("C", en, scope_key)
		if _exists_by_field("Customer", "customer_name", name):
			continue
		doc = frappe.get_doc({"doctype": "Customer", "customer_name": name, "customer_name_ar": ar, **_scoped("Customer", **common)})
		doc.flags.ignore_branch_access = True
		doc.insert(ignore_permissions=True)
		created["customers"].append(doc.name)

	for en, ar in _SUPPLIERS:
		name = _demo_name("S", en, scope_key)
		if _exists_by_field("Supplier", "supplier_name", name):
			continue
		doc = frappe.get_doc({"doctype": "Supplier", "supplier_name": name, "supplier_name_ar": ar, **_scoped("Supplier", **common)})
		doc.flags.ignore_branch_access = True
		doc.insert(ignore_permissions=True)
		created["suppliers"].append(doc.name)

	uom = frappe.db.get_value("UOM", {"uom_name": "Nos"}, "name") or frappe.db.get_value("UOM", {}, "name")
	for code, en, ar, ptype in _ITEMS:
		item_code = _demo_name("I", code, scope_key)
		if _exists_by_field("Item", "item_code", item_code):
			continue
		item_scope = {"company": company, "activity": activity}
		doc = frappe.get_doc({
			"doctype": "Item",
			"item_code": item_code,
			"item_name": en,
			"item_name_ar": ar,
			"product_type": ptype,
			"stock_uom": uom,
			"is_stock_item": 1 if ptype in ("Raw Material", "Traditional Product") else 0,
			**_scoped("Item", **item_scope),
		})
		doc.flags.ignore_branch_access = True
		doc.insert(ignore_permissions=True)
		created["items"].append(doc.name)

	for en, ar in _EMPLOYEES:
		emp_code = _demo_name("E", en.split()[-1] if en.split() else en, scope_key)
		if _exists_by_field("Employee", "employee_code", emp_code):
			continue
		doc = frappe.get_doc({
			"doctype": "Employee",
			"employee_code": emp_code,
			"employee_name": en,
			"employee_name_ar": ar,
			**_scoped("Employee", **common),
		})
		doc.flags.ignore_branch_access = True
		doc.insert(ignore_permissions=True)
		created["employees"].append(doc.name)

	# Activity scope provisioning: warehouses / cost center / COA + GL accounts.
	try:
		from omnexa_core.omnexa_core.activity_manager import provision_activity_scope

		prov = provision_activity_scope(activity=activity, branch=branch, company=company, create_cost_center=1)
		created["scope"] = {
			"warehouse_group": (prov.get("created") or {}).get("warehouse_group"),
			"warehouses": len((prov.get("created") or {}).get("warehouses") or []),
			"coa_root": (prov.get("created") or {}).get("coa_root"),
			"gl_accounts": len((prov.get("created") or {}).get("gl_accounts") or []),
		}
	except Exception as exc:
		frappe.log_error(f"demo scope provisioning failed: {exc}")
		created["errors"].append(str(exc)[:200])

	frappe.db.commit()
	return {"scope": {"company": company, "branch": branch, "activity": activity}, "created": created}


# ---------------------------------------------------------------------------
# Purge — delete every DEMO- master inside the chosen scope
# ---------------------------------------------------------------------------

_DEMO_SPECS = (
	# (doctype, marker_field) — the field carrying the DEMO- prefix
	("Customer", "customer_name"),
	("Supplier", "supplier_name"),
	("Item", "item_code"),
	("Employee", "employee_code"),
)


@frappe.whitelist(methods=["POST"])
def purge_demo_data(company: str | None = None, branch: str | None = None, activity: str | None = None) -> dict:
	"""Delete all DEMO- masters in scope. Empty args = purge everything demo."""
	_require_demo_admin()
	deleted: dict[str, int] = {}
	errors: list[str] = []

	for doctype, name_field in _DEMO_SPECS:
		filters = {name_field: ("like", f"{_DEMO_PREFIX}%")}
		if company and frappe.db.has_column(doctype, "company"):
			filters["company"] = company
		if branch and frappe.db.has_column(doctype, "branch"):
			filters["branch"] = branch
		if activity and frappe.db.has_column(doctype, "activity"):
			filters["activity"] = activity
		names = frappe.get_all(doctype, filters=filters, pluck="name")
		count = 0
		for name in names:
			try:
				frappe.delete_doc(doctype, name, force=True, ignore_permissions=True)
				count += 1
			except Exception as exc:
				errors.append(f"{doctype} {name}: {str(exc)[:120]}")
		deleted[doctype] = count

	frappe.db.commit()
	return {"deleted": deleted, "errors": errors}


@frappe.whitelist()
def demo_data_status(company: str | None = None, branch: str | None = None, activity: str | None = None) -> dict:
	"""How many DEMO- records exist in the current scope (for the UI badge)."""
	_require_demo_admin()
	out = {}
	for doctype, name_field in _DEMO_SPECS:
		filters = {name_field: ("like", f"{_DEMO_PREFIX}%")}
		if company and frappe.db.has_column(doctype, "company"):
			filters["company"] = company
		if branch and frappe.db.has_column(doctype, "branch"):
			filters["branch"] = branch
		if activity and frappe.db.has_column(doctype, "activity"):
			filters["activity"] = activity
		try:
			out[doctype] = frappe.db.count(doctype, filters)
		except Exception:
			out[doctype] = 0
	return out
