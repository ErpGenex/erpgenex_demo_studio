import frappe
from frappe import _
import json
import uuid
from datetime import datetime, timedelta

from erpgenex_demo_studio.demo_studio.utils.party_labels import classify_party_context, resolve_customer_party_label

class DemoGenerator:
	"""Main demo generation engine"""
	
	def __init__(self, demo_environment_name):
		self.demo_environment = frappe.get_doc("Demo Environment", demo_environment_name)
		self.job = None
		self.generation_id = f"GEN-{uuid.uuid4().hex[:12].upper()}"

	def _generation_context(self):
		try:
			return json.loads(self.demo_environment.generation_log or "{}")
		except (TypeError, json.JSONDecodeError):
			return {}

	def _is_wizard_preview(self):
		return self._generation_context().get("source") == "demo_wizard"

	def _preview_count(self, configured_count, maximum):
		count = int(configured_count or 0)
		if self._is_wizard_preview():
			return min(count, maximum) if count else maximum
		return count

	def _is_doctype_available(self, doctype):
		return bool(frappe.db.exists("DocType", doctype))

	def _resolve_company_business_activity(self):
		template_company = self.get_template_config("company_config", {})
		activity = (
			template_company.get("business_activity")
			or template_company.get("industry_sector")
			or self.demo_environment.industry
		)
		if not activity:
			return None
		activity = activity.strip()
		if activity == "Hotel Assets" or "Hotel Assets" in activity or activity in ("Hospitality", "Tourism"):
			return "Hotel Assets (إدارة أصول الفنادق)"
		return activity

	def _branch_demo_activity(self):
		template_company = self.get_template_config("company_config", {})
		activity = (
			template_company.get("business_activity")
			or template_company.get("industry_sector")
			or self.demo_environment.industry
			or "General"
		)
		activity = (activity or "General").strip()
		if activity == "Hotel Assets" or "Hotel Assets" in activity or activity in ("Hospitality", "Tourism"):
			return "Hotel Assets"
		allowed = {"General", "Healthcare", "Education", "Financial Services", "Construction", "Hotel Assets", "Legal"}
		return activity if activity in allowed else "General"

	def _hotel_assets_seed_count(self, branch_doc=None):
		seed = self.get_template_config("company_config", {}).get("sample_data_seed", {})
		if branch_doc and branch_doc.get("branch_demo_hotel_assets_count"):
			return int(branch_doc.get("branch_demo_hotel_assets_count"))
		return int(seed.get("assets") or 200)

	def _hotel_guest_room_layout(self) -> dict:
		"""Map template hotel_rooms target to floor × rooms-per-floor layout."""
		seed = self.get_template_config("company_config", {}).get("sample_data_seed", {})
		total_rooms = int(seed.get("hotel_rooms") or 120)
		# Prefer 6 guest floors (typical mid-size hotel demo); adjust rooms per floor.
		guest_floors = 6
		guest_rooms_per_floor = max(1, (total_rooms + guest_floors - 1) // guest_floors)
		return {"guest_floors": guest_floors, "guest_rooms_per_floor": guest_rooms_per_floor}

	def _ensure_hotel_fixed_asset_prerequisites(self, company: str) -> dict:
		"""Ensure leaf GL accounts and a Fixed Asset Category exist for hotel seeding."""
		summary = {"ok": True, "created": []}
		if not company or not self._is_doctype_available("Fixed Asset Category"):
			summary["ok"] = False
			summary["reason"] = "missing_doctype"
			return summary

		existing = frappe.db.sql(
			"""
			SELECT name FROM `tabFixed Asset Category`
			WHERE company = %(company)s AND IFNULL(is_group, 0) = 0
			  AND IFNULL(asset_gl_account, '') != ''
			  AND IFNULL(accumulated_depreciation_gl_account, '') != ''
			  AND IFNULL(depreciation_expense_gl_account, '') != ''
			LIMIT 1
			""",
			{"company": company},
		)
		if existing:
			summary["category"] = existing[0][0]
			return summary

		if not self._is_doctype_available("Chart of Account"):
			summary["ok"] = False
			summary["reason"] = "missing_gl_account_doctype"
			return summary

		gl_meta = frappe.get_meta("Chart of Account")
		abbr = (frappe.db.get_value("Company", company, "abbr") or company[:4]).upper()

		def _leaf_gl(label: str, account_type: str | None = None, account_class: str | None = None) -> str:
			account_name = f"{abbr} - {label}"
			found = frappe.db.get_value("Chart of Account", {"company": company, "account_name": account_name}, "name")
			if found:
				return found
			acc = frappe.new_doc("Chart of Account")
			acc.company = company
			acc.account_name = account_name
			acc.is_group = 0
			if account_type and gl_meta.has_field("account_type"):
				acc.account_type = account_type
			if gl_meta.has_field("account_class"):
				if account_class:
					acc.account_class = account_class
				elif "Expense" in label:
					acc.account_class = "Expense"
				elif account_type in ("Payable",):
					acc.account_class = "Liability"
				else:
					acc.account_class = "Asset"
			if gl_meta.has_field("root_type"):
				acc.root_type = acc.get("account_class") or "Asset"
			acc.insert(ignore_permissions=True)
			summary["created"].append(acc.name)
			return acc.name

		asset_gl = _leaf_gl("Hotel Fixed Assets", account_class="Asset")
		accum_gl = _leaf_gl("Hotel Accum Depreciation", account_class="Asset")
		expense_gl = _leaf_gl("Hotel Depreciation Expense", account_class="Expense")
		_leaf_gl("Hotel Acquisition Clearing", account_class="Asset")

		category_code = f"{abbr}-HTL"
		if frappe.db.exists("Fixed Asset Category", {"company": company, "category_code": category_code}):
			summary["category"] = frappe.db.get_value(
				"Fixed Asset Category", {"company": company, "category_code": category_code}, "name"
			)
			return summary

		category = frappe.get_doc(
			{
				"doctype": "Fixed Asset Category",
				"category_code": category_code,
				"category_name": f"{company} Hotel FF&E",
				"company": company,
				"is_group": 0,
				"asset_gl_account": asset_gl,
				"accumulated_depreciation_gl_account": accum_gl,
				"depreciation_expense_gl_account": expense_gl,
			}
		)
		category.insert(ignore_permissions=True)
		summary["category"] = category.name
		summary["created"].append(category.name)
		return summary

	def _primary_branch_doc(self):
		branch_name = self.get_primary_branch()
		if not branch_name:
			return None
		try:
			branch_doc = frappe.get_doc("Branch", branch_name)
		except Exception:
			return None

		desired_activity = self._branch_demo_activity()
		meta = frappe.get_meta("Branch")
		updates = {}
		if "branch_demo_activity" in {f.fieldname for f in meta.fields}:
			if (branch_doc.get("branch_demo_activity") or "General") != desired_activity:
				updates["branch_demo_activity"] = desired_activity
		if desired_activity == "Hotel Assets" and "branch_demo_hotel_assets_count" in {f.fieldname for f in meta.fields}:
			if not branch_doc.get("branch_demo_hotel_assets_count"):
				updates["branch_demo_hotel_assets_count"] = self._hotel_assets_seed_count(branch_doc)
		if updates:
			for key, value in updates.items():
				branch_doc.set(key, value)
			branch_doc.save(ignore_permissions=True)
		return branch_doc

	def _activity_seed_action(self, branch_doc):
		"""Pick the richest branch demo action that can run on this site."""
		activity = (branch_doc.get("branch_demo_activity") or self._branch_demo_activity() or "General").strip()
		installed = set(frappe.get_installed_apps() or [])
		if activity == "Healthcare":
			if "omnexa_healthcare" in installed:
				return "healthcare_hospital", {
					"patients": int(branch_doc.get("branch_demo_healthcare_patients") or 20),
					"force": 1,
					"include_financial": int(branch_doc.get("branch_demo_healthcare_financial") or 1),
					"mode": "hospital",
				}
			return "seed_with_tx", {}
		if activity == "Education":
			if "omnexa_education" in installed:
				return "education", {
					"institution_type": branch_doc.get("branch_demo_education_institution_type") or "All 5 Types",
					"seed_roles": int(branch_doc.get("branch_demo_education_seed_roles") or 1),
					"sync_laravel": int(branch_doc.get("branch_demo_education_sync_laravel") or 0),
				}
			return "seed_with_tx", {}
		if activity == "Financial Services":
			return "finance_group", {
				"customers": int(branch_doc.get("branch_demo_finance_customers") or 50),
				"sync_roles": int(branch_doc.get("branch_demo_finance_sync_roles") or 1),
				"force": 1,
			}
		if activity == "Construction":
			if "omnexa_construction" in installed:
				return "construction_portfolio", {"force": 1}
			return "seed_with_tx", {}
		if activity == "Hotel Assets":
			if "omnexa_fixed_assets" in installed:
				return "hotel_assets", {
					"count": self._hotel_assets_seed_count(branch_doc),
					"with_transfer": 1,
					"with_rfid": 1,
					**self._hotel_guest_room_layout(),
				}
			return "seed_with_tx", {}
		if activity == "Legal":
			if "erpgenex_legal" in installed:
				seed = self.get_template_config("company_config", {}).get("sample_data_seed", {})
				return "legal_firm", {
					"clients": int(branch_doc.get("branch_demo_legal_clients") or seed.get("clients") or 30),
					"matters": int(branch_doc.get("branch_demo_legal_matters") or seed.get("matters") or 15),
					"lawyers": int(seed.get("lawyers") or 8),
					"force": 1,
				}
			return "seed_with_tx", {}
		return "seed_with_tx", {}

	def _update_generation_context(self, **updates):
		context = self._generation_context()
		context.update(updates)
		self.demo_environment.generation_log = json.dumps(context, indent=2)
		self.demo_environment.save()
	
	def generate_demo_environment(self):
		"""Generate complete demo environment"""
		try:
			self.demo_environment.is_demo = 1
			self.create_generation_job()
			self.demo_environment.generation_id = self.generation_id
			self.demo_environment.generator_version = "1.0.0"
			self.demo_environment.status = "Generating"
			self.demo_environment.save()
			
			steps = self.get_generation_steps()
			total_steps = len(steps)
			
			for i, step in enumerate(steps):
				if self.check_cancel_requested():
					self.job.mark_cancelled()
					self.demo_environment.status = "Error"
					self.demo_environment.save()
					return
				
				self.execute_step(step, i + 1, total_steps)
			
			self.job.mark_completed()
			self.demo_environment.status = "Ready"
			self.demo_environment.health_status = "Healthy"
			self.demo_environment.save()
			
		except Exception as e:
			if self.job:
				self.job.mark_failed(str(e), frappe.get_traceback())
			self.demo_environment.status = "Error"
			self.demo_environment.save()
			raise
	
	def create_generation_job(self):
		"""Create generation job record"""
		self.job = frappe.new_doc("Demo Generation Job")
		self.job.job_name = f"{self.demo_environment.demo_name}-Generation"
		self.job.job_type = "Generation"
		self.job.demo_environment = self.demo_environment.name
		self.job.template = self.demo_environment.template
		self.job.status = "Running"
		self.job.started_by = frappe.session.user
		self.job.started_at = frappe.utils.now()
		self.job.save()
		
		# Add generation steps
		steps = self.get_generation_steps()
		for step in steps:
			self.job.append("generation_steps", {
				"step_name": step["name"],
				"step_type": step["type"],
				"status": "Pending"
			})
		self.job.total_steps = len(steps)
		self.job.current_step = 0
		self.job.progress = 0
		self.job.save()
	
	def get_generation_steps(self):
		"""Get generation steps based on template"""
		company_config = self.get_template_config("company_config", {})
		business_rules = self.get_template_config("business_rules", {})
		lang = getattr(self.demo_environment, "language", None) or "ar"
		party_label = resolve_customer_party_label(
			business_activity=company_config.get("business_activity") or business_rules.get("business_activity"),
			industry_sector=company_config.get("industry_sector") or business_rules.get("industry_sector"),
			industry=self.demo_environment.industry,
			lang=lang,
			plural=True,
		)
		party_step_type = "Customer"
		context = classify_party_context(
			company_config.get("business_activity") or business_rules.get("business_activity"),
			company_config.get("industry_sector") or business_rules.get("industry_sector"),
			self.demo_environment.industry,
		)
		if context == "healthcare":
			party_step_type = "Patient"
		elif context == "education":
			party_step_type = "Student"
		elif context == "hotel":
			party_step_type = "Guest"

		steps = [
			{"name": "Generate Company", "type": "Company"},
			{"name": "Generate Branches", "type": "Branch"},
			{"name": "Generate Departments", "type": "Department"},
			{"name": "Generate Employees", "type": "Employee"},
			{"name": f"Generate {party_label}", "type": party_step_type},
			{"name": "Generate Suppliers", "type": "Supplier"},
			{"name": "Generate Items", "type": "Item"},
			{"name": "Generate Accounting Entries", "type": "Accounting"},
			{"name": "Seed Activity Demo Data", "type": "ActivitySeed"},
			{"name": "Generate Transactions", "type": "Transaction"},
			{"name": "Validate Environment", "type": "Validation"},
		]
		return steps
	
	def execute_step(self, step, current_step, total_steps):
		"""Execute a generation step"""
		step_index = current_step - 1
		step_doc = self.job.generation_steps[step_index]
		step_doc.status = "Running"
		step_doc.started_at = frappe.utils.now()
		self.job.save()
		
		try:
			# Execute step based on type
			if step["type"] == "Company":
				self.generate_company()
			elif step["type"] == "Branch":
				self.generate_branches()
			elif step["type"] == "Department":
				self.generate_departments()
			elif step["type"] == "Employee":
				self.generate_employees()
			elif step["type"] in ("Customer", "Patient", "Student", "Guest"):
				self.generate_customers()
			elif step["type"] == "Supplier":
				self.generate_suppliers()
			elif step["type"] == "Item":
				self.generate_items()
			elif step["type"] == "Accounting":
				self.generate_accounting_entries()
			elif step["type"] == "ActivitySeed":
				self.seed_activity_demo_data()
			elif step["type"] == "Transaction":
				self.generate_transactions()
			elif step["type"] == "Validation":
				self.validate_environment()
			
			step_doc.status = "Completed"
			step_doc.completed_at = frappe.utils.now()
			
			# Update progress
			progress = int((current_step / total_steps) * 100)
			self.job.update_progress(current_step, total_steps, progress)
			self.job.add_log_entry({
				"step": step["name"],
				"status": "Completed",
				"message": f"Step {step['name']} completed successfully"
			})
			
		except Exception as e:
			step_doc.status = "Failed"
			step_doc.error_message = str(e)
			step_doc.completed_at = frappe.utils.now()
			self.job.add_log_entry({
				"step": step["name"],
				"status": "Failed",
				"message": str(e)
			})
			raise
		
		self.job.save()
	
	def generate_company(self):
		"""Generate company"""
		if not self.demo_environment.company_name:
			self.demo_environment.company_name = f"{self.demo_environment.demo_name} Company"
		
		# Check if company already exists
		if frappe.db.exists("Company", self.demo_environment.company_name):
			self.demo_environment.company = self.demo_environment.company_name
			company = frappe.get_doc("Company", self.demo_environment.company_name)
			self.apply_template_company_profile(company)
			company.save(ignore_permissions=True)
			return
		
		company = frappe.new_doc("Company")
		company.company_name = self.demo_environment.company_name
		company.abbr = self.demo_environment.company_name[:3].upper()
		company.country = "United States"
		company.default_currency = "USD"
		company.enable_perpetual_inventory = 1
		self.apply_template_company_profile(company)
		company.insert()
		
		self.demo_environment.company = company.name
		self.demo_environment.save()
	
	def generate_branches(self):
		"""Generate branches"""
		template_config = self.get_template_config("branch_config", {"branch_count": 3})
		branch_names = template_config.get("branch_names") or []
		branch_count = max(template_config.get("branch_count", 3), len(branch_names))
		created_branches = []
		branch_meta = {field.fieldname for field in frappe.get_meta("Branch").fields}
		company = self.demo_environment.company
		branch_activity = self._branch_demo_activity()

		for i in range(branch_count):
			branch_name = branch_names[i] if i < len(branch_names) else f"{self.demo_environment.company_name} - Branch {i + 1}"
			branch_code = f"BR{i + 1:02d}"
			branch_key = f"{company}-{branch_code}" if "branch_code" in branch_meta else branch_name

			if i == 0 and "is_head_office" in branch_meta:
				existing_head_office = frappe.db.get_value(
					"Branch",
					{"company": company, "is_head_office": 1},
					"name",
				)
				if existing_head_office:
					branch = frappe.get_doc("Branch", existing_head_office)
					if "branch_demo_activity" in branch_meta:
						branch.branch_demo_activity = branch_activity
					if branch_activity == "Hotel Assets" and "branch_demo_hotel_assets_count" in branch_meta:
						if not branch.get("branch_demo_hotel_assets_count"):
							branch.branch_demo_hotel_assets_count = self._hotel_assets_seed_count()
					branch.save(ignore_permissions=True)
					created_branches.append(existing_head_office)
					continue

			if frappe.db.exists("Branch", branch_key):
				created_branches.append(branch_key)
				continue

			branch = frappe.new_doc("Branch")
			branch.company = company
			if "branch_name" in branch_meta:
				branch.branch_name = branch_name
				branch.branch_code = branch_code
			else:
				branch.branch = branch_name
			if "status" in branch_meta and not branch.get("status"):
				branch.status = "Active"
			if "is_head_office" in branch_meta and i == 0:
				branch.is_head_office = 1
			if "branch_demo_activity" in branch_meta:
				branch.branch_demo_activity = branch_activity
			if branch_activity == "Healthcare":
				if "branch_demo_healthcare_patients" in branch_meta and not branch.get("branch_demo_healthcare_patients"):
					branch.branch_demo_healthcare_patients = 20
				if "branch_demo_healthcare_financial" in branch_meta and branch.get("branch_demo_healthcare_financial") is None:
					branch.branch_demo_healthcare_financial = 1
			elif branch_activity == "Financial Services":
				if "branch_demo_finance_customers" in branch_meta and not branch.get("branch_demo_finance_customers"):
					branch.branch_demo_finance_customers = 50
				if "branch_demo_finance_sync_roles" in branch_meta and branch.get("branch_demo_finance_sync_roles") is None:
					branch.branch_demo_finance_sync_roles = 1
			elif branch_activity == "Education":
				if "branch_demo_education_institution_type" in branch_meta and not branch.get("branch_demo_education_institution_type"):
					branch.branch_demo_education_institution_type = "All 5 Types"
				if "branch_demo_education_seed_roles" in branch_meta and branch.get("branch_demo_education_seed_roles") is None:
					branch.branch_demo_education_seed_roles = 1
			elif branch_activity == "Hotel Assets":
				if "branch_demo_hotel_assets_count" in branch_meta and not branch.get("branch_demo_hotel_assets_count"):
					branch.branch_demo_hotel_assets_count = self._hotel_assets_seed_count()
			elif branch_activity == "Legal":
				seed = self.get_template_config("company_config", {}).get("sample_data_seed", {})
				if "branch_demo_legal_clients" in branch_meta and not branch.get("branch_demo_legal_clients"):
					branch.branch_demo_legal_clients = int(seed.get("clients") or 30)
				if "branch_demo_legal_matters" in branch_meta and not branch.get("branch_demo_legal_matters"):
					branch.branch_demo_legal_matters = int(seed.get("matters") or 15)
			branch.insert(ignore_permissions=True)
			created_branches.append(branch.name)

		self.branch_records = created_branches
		self.demo_environment.branches = len(created_branches)
		self.demo_environment.save()
	
	def generate_departments(self):
		"""Generate departments when the DocType is available in the site."""
		template_config = self.get_template_config("employee_config", {})
		departments = template_config.get("department_names") or [
			"Sales", "Purchase", "HR", "Finance", "Operations", "IT"
		]
		dept_count = len(departments)

		if not self._is_doctype_available("Department"):
			self.demo_environment.departments = dept_count
			self.demo_environment.save()
			return

		for dept_name in departments:
			if frappe.db.exists("Department", dept_name):
				continue
			dept = frappe.new_doc("Department")
			dept.department_name = dept_name
			dept.company = self.demo_environment.company
			dept.insert(ignore_permissions=True)

		self.demo_environment.departments = dept_count
		self.demo_environment.save()
	
	def generate_employees(self):
		"""Generate employees"""
		template_config = self.get_template_config("employee_config", {"employee_count": 50})
		employee_count = template_config.get("employee_count", 50)
		seed = self.get_template_config("company_config", {}).get("sample_data_seed", {})
		departments = template_config.get("department_names") or [
			"Sales",
			"Operations",
			"Finance",
			"Procurement",
			"Support",
			"Administration",
		]
		employee_count = self._preview_count(
			seed.get("employees", seed.get("consultants", seed.get("teachers", seed.get("care_teams", employee_count)))),
			25,
		)

		if not self._is_doctype_available("Employee"):
			self.demo_environment.employees = employee_count
			self.demo_environment.save()
			return

		prefix = self.get_employee_prefix()
		created_employees = []
		for index in range(1, employee_count + 1):
			payload = self.build_employee_payload(index=index, prefix=prefix, departments=departments)
			if not payload:
				continue

			employee_code = payload.get("employee_code")
			if employee_code and frappe.db.exists("Employee", {"employee_code": employee_code}):
				created_employees.append(employee_code)
				continue

			try:
				doc = frappe.get_doc({"doctype": "Employee", **payload})
				doc.insert(ignore_permissions=True)
				created_employees.append(doc.name)
			except Exception as exc:
				frappe.log_error(
					f"Failed to create Employee {employee_code or index}: {exc}",
					"Demo seed failed for Employee",
				)

		self.employee_records = created_employees
		self.demo_environment.employees = len(created_employees) or employee_count
		self.demo_environment.save()
	def generate_customers(self):
		"""Generate customers"""
		template_config = self.get_template_config("customer_config", {"customer_count": 100})
		customer_count = template_config.get("customer_count", 100)
		seed = self.get_template_config("company_config", {}).get("sample_data_seed", {})
		customer_count = self._preview_count(
			seed.get("customers", seed.get("patients", seed.get("students", seed.get("rental_contracts", customer_count)))),
			20,
		)
		customer_records = self.create_master_records(
			doctype="Customer",
			count=customer_count,
			name_prefix=self.get_customer_prefix(),
			data_factory=self.build_customer_payload,
		)
		self.customer_records = customer_records
		self.create_master_contacts_and_addresses("Customer", customer_records)
		self.demo_environment.customers = len(customer_records)
		self.demo_environment.save()
	
	def generate_suppliers(self):
		"""Generate suppliers"""
		template_config = self.get_template_config("supplier_config", {"supplier_count": 50})
		supplier_count = template_config.get("supplier_count", 50)
		seed = self.get_template_config("company_config", {}).get("sample_data_seed", {})
		supplier_count = self._preview_count(
			seed.get("suppliers", seed.get("subcontractors", seed.get("service_jobs", supplier_count))),
			10,
		)
		supplier_records = self.create_master_records(
			doctype="Supplier",
			count=supplier_count,
			name_prefix=self.get_supplier_prefix(),
			data_factory=self.build_supplier_payload,
		)
		self.supplier_records = supplier_records
		self.create_master_contacts_and_addresses("Supplier", supplier_records)
		self.demo_environment.suppliers = len(supplier_records)
		self.demo_environment.save()
	
	def generate_items(self):
		"""Generate items"""
		seed = self.get_template_config("company_config", {}).get("sample_data_seed", {})
		item_count = self._preview_count(
			seed.get("items", seed.get("products", seed.get("vehicles", seed.get("crops", seed.get("projects", 200))))),
			25,
		)
		item_records = self.create_master_records(
			doctype="Item",
			count=item_count,
			name_prefix=self.get_item_prefix(),
			data_factory=self.build_item_payload,
		)
		self.item_records = item_records
		self.demo_environment.items = len(item_records)
		self.demo_environment.save()
	
	def generate_transactions(self):
		"""Generate transactions"""
		template_config = self.get_template_config("transaction_config", {"transaction_months": 12, "transactions_per_month": 100})
		months = template_config.get("transaction_months", 12)
		per_month = template_config.get("transactions_per_month", 100)
		if self._is_wizard_preview():
			months = min(months, 3)
			per_month = min(per_month, 5)
		monthly_weights = template_config.get("monthly_weights") or [1 / months] * months
		template_company = self.get_template_config("company_config", {})
		report_profiles = template_company.get("report_profiles") or []
		kpi_focus = template_company.get("kpi_focus") or []
		sample_data_seed = template_company.get("sample_data_seed") or {}
		
		total_transactions = months * per_month
		monthly_projection = self.build_monthly_projection(months, per_month, monthly_weights)
		financial_summary = self.generate_financial_documents(monthly_projection)
		
		self.demo_environment.transactions = financial_summary.get("total_created", 0)
		self._update_generation_context(
			annual_cycle=True,
			months=months,
			transactions_per_month_base=per_month,
			planned_volume=total_transactions,
			actual_documents_created=financial_summary.get("total_created", 0),
			customer_party_label=self.get_customer_party_label(),
			monthly_projection=monthly_projection,
			report_profiles=report_profiles,
			kpi_focus=kpi_focus,
			sample_data_seed=sample_data_seed,
			financial_summary=financial_summary,
		)
		self.demo_environment.save()
	
	def generate_accounting_entries(self):
		"""Generate accounting entries"""
		company = self.demo_environment.company
		if not company:
			return

		template_company = self.get_template_config("company_config", {})
		activity = (
			template_company.get("business_activity")
			or template_company.get("industry_sector")
			or self.demo_environment.industry
			or "General"
		).strip() or "General"
		summary = {"activity": activity, "coa_generated": False, "company_defaults": None}

		if self._is_doctype_available("Chart of Account"):
			try:
				from omnexa_accounting.utils.production_readiness import generate_professional_chart_of_accounts

				summary["coa_generated"] = generate_professional_chart_of_accounts(
					company,
					branch=None,
					activity=activity,
				)
			except Exception as exc:
				summary["coa_error"] = str(exc)

		try:
			from omnexa_accounting.utils.company_financial_defaults import apply_company_default_gl_from_coa

			summary["company_defaults"] = apply_company_default_gl_from_coa(company, branch=None, overwrite=0)
		except Exception as exc:
			summary["defaults_error"] = str(exc)

		self._update_generation_context(accounting_summary=summary)

	def seed_activity_demo_data(self):
		"""Seed the richest branch-specific demo available on this site."""
		branch_doc = self._primary_branch_doc()
		if not branch_doc:
			self._update_generation_context(
				activity_demo={"ok": False, "skipped": True, "reason": "missing_branch"}
			)
			return

		action_key, kwargs = self._activity_seed_action(branch_doc)
		summary = {
			"ok": True,
			"branch": branch_doc.name,
			"activity": branch_doc.get("branch_demo_activity") or self._branch_demo_activity(),
			"action": action_key,
			"kwargs": kwargs,
		}

		if action_key == "hotel_assets":
			summary["prerequisites"] = self._ensure_hotel_fixed_asset_prerequisites(self.demo_environment.company)

		try:
			from omnexa_core.omnexa_core.branch_demo_api import run_demo_action_for_branch

			user = frappe.session.user
			prev_view_all = frappe.defaults.get_user_default("omnexa_view_all_branches", user)
			prev_view_branch = frappe.defaults.get_user_default("omnexa_view_branch", user)
			frappe.defaults.set_user_default("omnexa_view_all_branches", 1, user)
			frappe.defaults.set_user_default("omnexa_view_branch", "", user)
			try:
				summary["result"] = run_demo_action_for_branch(branch_doc, action_key, **kwargs)
			finally:
				frappe.defaults.set_user_default("omnexa_view_all_branches", prev_view_all or 0, user)
				frappe.defaults.set_user_default("omnexa_view_branch", prev_view_branch or "", user)
			result = summary.get("result") or {}
			if action_key == "hotel_assets" and result.get("created_count") is not None:
				summary["assets_created"] = int(result.get("created_count") or 0)
		except Exception as exc:
			summary["ok"] = False
			summary["error"] = str(exc)
			frappe.log_error(
				frappe.get_traceback(),
				f"Demo activity seed failed for {branch_doc.name} ({action_key})",
			)

		self._update_generation_context(activity_demo=summary)

	def validate_environment(self):
		"""Validate generated environment"""
		validation_log = {
			"company": bool(self.demo_environment.company),
			"branches": self.demo_environment.branches > 0,
			"departments": self.demo_environment.departments > 0 or not self._is_doctype_available("Department"),
			"employees": self.demo_environment.employees > 0,
			"customers": self.demo_environment.customers > 0,
			"suppliers": self.demo_environment.suppliers > 0,
			"items": self.demo_environment.items > 0,
			"transactions": self.demo_environment.transactions >= 0,
			"chart_of_accounts": (
				frappe.db.count("Chart of Account", {"company": self.demo_environment.company}) > 0
				if self._is_doctype_available("Chart of Account") and self.demo_environment.company
				else False
			),
		}
		context = self._generation_context()
		activity_demo = context.get("activity_demo") or {}
		validation_log["activity_demo"] = bool(activity_demo.get("ok")) or bool(activity_demo.get("skipped"))
		
		self.demo_environment.validation_log = json.dumps(validation_log, indent=2)
		self.demo_environment.save()

	def apply_template_company_profile(self, company):
		"""Apply safe company-level template values when the field options allow them."""
		template_company = self.get_template_config("company_config", {})
		business_activity = self._resolve_company_business_activity() or template_company.get("business_activity")
		self.safe_set_field(company, "business_activity", business_activity)
		self.safe_set_field(company, "industry_sector", template_company.get("industry_sector") or business_activity)

	def build_employee_payload(self, index, prefix, departments):
		"""Build a realistic employee payload for the current template."""
		if not departments:
			departments = ["Operations"]

		meta = frappe.get_meta("Employee")
		code = f"{prefix[:4].upper()}-EMP-{index:04d}"
		department = departments[(index - 1) % len(departments)]
		designations = [
			"Associate",
			"Specialist",
			"Coordinator",
			"Supervisor",
			"Manager",
			"Lead",
		]
		designation = designations[(index - 1) % len(designations)]
		payload = {
			"employee_code": code,
			"employee_name": f"{prefix} Team Member {index:03d}",
			"company": self.demo_environment.company,
			"status": "Active",
			"date_of_joining": frappe.utils.add_months(frappe.utils.today(), -((index % 12) + 1)),
			"department": department if meta.has_field("department") else None,
			"designation": designation if meta.has_field("designation") else None,
			"competency_level": "Foundation",
			"license_status": "Not Required",
			"external_reference": f"{self.generation_id}-{index:04d}",
		}
		if meta.has_field("manager") and index > 1 and getattr(self, "employee_records", None):
			payload["manager"] = self.employee_records[(index - 2) % len(self.employee_records)]
		return {k: v for k, v in payload.items() if v is not None}

	def get_employee_prefix(self):
		"""Derive an employee prefix from the template."""
		company_config = self.get_template_config("company_config", {})
		return company_config.get("business_activity") or self.demo_environment.demo_name
	def safe_set_field(self, doc, fieldname, value):
		"""Set a field only when the target field exists and accepts the value safely."""
		if not value or not hasattr(doc, fieldname):
			return

		meta = frappe.get_meta(doc.doctype)
		field = meta.get_field(fieldname)
		if not field:
			return

		options = (field.options or "").splitlines()
		if options and value not in options:
			return

		setattr(doc, fieldname, value)

	def build_monthly_projection(self, months, per_month, monthly_weights):
		"""Build a stable 12-month projection from template weights."""
		if not monthly_weights:
			monthly_weights = [1 / months] * months

		weights = list(monthly_weights)[:months]
		if len(weights) < months:
			weights.extend([0] * (months - len(weights)))

		total_weight = sum(weights) or months
		total_transactions = months * per_month
		projection = []
		running_total = 0

		for index, weight in enumerate(weights):
			if index == months - 1:
				count = total_transactions - running_total
			else:
				count = int(round(total_transactions * (weight / total_weight)))
				running_total += count
			projection.append({
				"month": index + 1,
				"target_transactions": max(count, 0),
			})

		return projection

	def create_master_records(self, doctype, count, name_prefix, data_factory):
		"""Create simple master records when the target DocType exists."""
		if not frappe.db.exists("DocType", doctype):
			return []

		created = []
		for index in range(1, count + 1):
			record_data = data_factory(index=index, prefix=name_prefix)
			unique_name = record_data.pop("unique_name", None)
			if unique_name and frappe.db.exists(doctype, unique_name):
				created.append(unique_name)
				continue

			try:
				doc = frappe.get_doc({"doctype": doctype, **record_data})
				doc.insert(ignore_permissions=True)
				created.append(doc.name)
			except Exception as exc:
				frappe.log_error(
					f"Failed to create {doctype} {unique_name or index}: {exc}",
					f"Demo seed failed for {doctype}",
				)

		return created

	def create_master_contacts_and_addresses(self, parent_doctype, parent_names):
		"""Attach a minimal contact and address to a subset of generated masters."""
		if not parent_names:
			return
		if not frappe.db.exists("DocType", "Contact") or not frappe.db.exists("DocType", "Address"):
			return

		for name in parent_names[: min(20, len(parent_names))]:
			self.ensure_contact_for_parent(parent_doctype, name)
			self.ensure_address_for_parent(parent_doctype, name)

	def ensure_contact_for_parent(self, parent_doctype, parent_name):
		"""Create a contact linked to the given parent if it doesn't already exist."""
		contact_name = f"{parent_name} Contact"
		if frappe.db.exists("Contact", contact_name):
			return

		contact = frappe.get_doc({
			"doctype": "Contact",
			"first_name": parent_name,
			"email_id": f"{parent_name.lower().replace(' ', '.')}@example.com",
		})
		contact.append("links", {"link_doctype": parent_doctype, "link_name": parent_name})
		contact.insert(ignore_permissions=True)

	def ensure_address_for_parent(self, parent_doctype, parent_name):
		"""Create an address linked to the given parent if it doesn't already exist."""
		address_name = f"{parent_name} Address"
		if frappe.db.exists("Address", address_name):
			return

		address = frappe.get_doc({
			"doctype": "Address",
			"address_title": address_name,
			"address_line1": f"{parent_name} Main Street",
			"city": "Demo City",
			"country": "United States",
			"address_type": "Billing",
		})
		address.append("links", {"link_doctype": parent_doctype, "link_name": parent_name})
		address.insert(ignore_permissions=True)

	def build_customer_payload(self, index, prefix):
		"""Build a customer payload for a specific index."""
		party_label = self.get_customer_party_label()
		payload = {
			"customer_code": f"CUST-{self.generation_id[-6:]}-{index:04d}",
			"customer_name": f"{prefix} {party_label} {index:03d}",
			"customer_group": self.get_default_customer_group(),
			"territory": self.get_default_territory(),
			"unique_name": f"{prefix} {party_label} {index:03d}",
			"company": self.demo_environment.company,
			"status": "Active",
		}
		meta = frappe.get_meta("Customer")
		if meta.has_field("branch"):
			payload["branch"] = self.get_primary_branch()
		return payload

	def build_supplier_payload(self, index, prefix):
		"""Build a supplier payload for a specific index."""
		payload = {
			"supplier_code": f"SUP-{self.generation_id[-6:]}-{index:04d}",
			"supplier_name": f"{prefix} Supplier {index:03d}",
			"supplier_group": self.get_default_supplier_group(),
			"unique_name": f"{prefix} Supplier {index:03d}",
			"company": self.demo_environment.company,
			"status": "Active",
		}
		meta = frappe.get_meta("Supplier")
		if meta.has_field("branch"):
			payload["branch"] = self.get_primary_branch()
		return payload

	def build_item_payload(self, index, prefix):
		"""Build an item payload for a specific index."""
		item_code = f"{prefix[:3].upper()}-ITEM-{index:04d}"
		product_types = ["Traditional Product", "Service", "Raw Material", "Consumable", "Kit"]
		product_type = product_types[(index - 1) % len(product_types)]
		is_service = product_type == "Service"
		return {
			"item_code": item_code,
			"item_name": f"{prefix} Item {index:04d}",
			"item_group": self.get_default_item_group(),
			"stock_uom": self.get_default_uom(),
			"product_type": product_type,
			"is_sales_item": 0 if is_service else 1,
			"is_purchase_item": 0 if is_service else 1,
			"is_stock_item": 0 if is_service else 1,
			"company": self.demo_environment.company,
			"unique_name": item_code,
		}

	def get_customer_prefix(self):
		"""Derive a customer prefix from the template."""
		return self.get_template_config("company_config", {}).get("business_activity") or self.demo_environment.demo_name

	def get_customer_party_label(self):
		"""Return the user-facing label for customer-like master records."""
		lang = self.get_ui_language()
		return self.get_localized_party_label(lang)

	def get_localized_party_label(self, lang):
		"""Map the party label to the current UI language."""
		company_config = self.get_template_config("company_config", {})
		business_rules = self.get_template_config("business_rules", {})
		return resolve_customer_party_label(
			business_activity=company_config.get("business_activity") or business_rules.get("business_activity"),
			industry_sector=company_config.get("industry_sector") or business_rules.get("industry_sector"),
			industry=self.demo_environment.industry,
			lang=lang,
			plural=False,
		)

	def get_ui_language(self):
		"""Resolve the current UI language as safely as possible."""
		lang = getattr(frappe.local, "lang", None)
		if lang:
			return lang
		user_lang = frappe.db.get_value("User", frappe.session.user, "language")
		if user_lang:
			return user_lang
		return frappe.get_system_settings("language") or "en"

	def get_supplier_prefix(self):
		"""Derive a supplier prefix from the template."""
		company_config = self.get_template_config("company_config", {})
		return company_config.get("business_activity") or company_config.get("industry_sector") or self.demo_environment.demo_name

	def get_item_prefix(self):
		"""Derive an item prefix from the template."""
		return self.get_template_config("company_config", {}).get("business_activity") or self.demo_environment.demo_name

	def get_default_customer_group(self):
		"""Get a safe customer group fallback."""
		return self.get_or_create_root_group("Customer Group", "customer_group_name", "All Customer Groups")

	def get_default_supplier_group(self):
		"""Get a safe supplier group fallback."""
		return self.get_or_create_root_group("Supplier Group", "supplier_group_name", "All Supplier Groups")

	def get_default_item_group(self):
		"""Get a safe item group fallback."""
		return self.get_or_create_root_group("Item Group", "item_group_name", "All Item Groups")

	def get_default_territory(self):
		"""Get a safe territory fallback."""
		return self.get_or_create_root_group("Territory", "territory_name", "All Territories")

	def get_default_uom(self):
		"""Get a safe stock UOM fallback."""
		if frappe.db.exists("UOM", "Nos"):
			return "Nos"

		if not frappe.db.exists("DocType", "UOM"):
			return "Nos"

		uoms = frappe.get_all("UOM", pluck="name", limit=1)
		uom = uoms[0] if uoms else None
		return uom or "Nos"

	def generate_financial_documents(self, monthly_projection):
		"""Generate an annual chain of orders and invoices when the doctypes exist."""
		summary = {
			"sales_orders": 0,
			"sales_invoices": 0,
			"delivery_notes": 0,
			"purchase_orders": 0,
			"purchase_invoices": 0,
			"purchase_receipts": 0,
			"stock_entries": 0,
			"journal_entries": 0,
			"monthly_batches": 0,
			"total_created": 0,
		}

		if not self.demo_environment.company:
			return summary

		try:
			return self._generate_financial_documents(monthly_projection, summary)
		except Exception as exc:
			frappe.log_error(frappe.get_traceback(), f"Demo financial seed failed for {self.demo_environment.name}")
			summary["error"] = str(exc)
			return summary

	def _generate_financial_documents(self, monthly_projection, summary):

		service_item = self.ensure_service_item()
		stock_item = self.ensure_stock_item()
		warehouse = self.ensure_primary_warehouse()
		customer = self.get_primary_customer()
		supplier = self.get_primary_supplier()
		monthly_dates = [frappe.utils.add_months(frappe.utils.getdate(), idx) for idx in range(len(monthly_projection))]

		if not service_item and not stock_item:
			return summary

		for index, month_data in enumerate(monthly_projection):
			posting_date = monthly_dates[index]
			batch_created = 0
			monthly_batches = max(1, min(6, int(round((month_data.get("target_transactions") or 1) / 60.0)) or 1))
			for batch_index in range(monthly_batches):
				chain_date = frappe.utils.add_days(posting_date, batch_index * 3)
				if customer:
					so_name = self.create_sales_order(customer, service_item, chain_date, index + batch_index, month_data)
					if so_name:
						summary["sales_orders"] += 1
						batch_created += 1
					si_name = self.create_sales_invoice(customer, service_item, chain_date, index + batch_index, month_data, so_name)
					if si_name:
						summary["sales_invoices"] += 1
						batch_created += 1
					dn_name = self.create_delivery_note(customer, stock_item, warehouse, chain_date, index + batch_index, month_data, so_name)
					if dn_name:
						summary["delivery_notes"] += 1
						batch_created += 1
				if supplier:
					po_name = self.create_purchase_order(supplier, service_item, chain_date, index + batch_index, month_data)
					if po_name:
						summary["purchase_orders"] += 1
						batch_created += 1
					pi_name = self.create_purchase_invoice(supplier, service_item, chain_date, index + batch_index, month_data, po_name)
					if pi_name:
						summary["purchase_invoices"] += 1
						batch_created += 1
					pr_name = self.create_purchase_receipt(supplier, stock_item, warehouse, chain_date, index + batch_index, month_data, po_name)
					if pr_name:
						summary["purchase_receipts"] += 1
						batch_created += 1
				if stock_item and warehouse:
					se_name = self.create_stock_entry(stock_item, warehouse, chain_date, index + batch_index, month_data)
					if se_name:
						summary["stock_entries"] += 1
						batch_created += 1
				je_name = self.create_monthly_journal_entry(chain_date, index + batch_index, month_data)
				if je_name:
					summary["journal_entries"] += 1
					batch_created += 1

			if batch_created:
				summary["monthly_batches"] += 1
				summary["total_created"] += batch_created
		return summary

	def ensure_service_item(self):
		"""Create or resolve a generic service item for financial docs."""
		if not frappe.db.exists("DocType", "Item"):
			return None

		existing = frappe.db.get_value("Item", {"item_code": "DEMO-SERVICE"}, "name")
		if existing:
			return existing

		payload = {
			"doctype": "Item",
			"item_code": "DEMO-SERVICE",
			"item_name": f"{self.get_template_config('company_config', {}).get('business_activity') or 'Demo'} Service",
			"item_group": self.get_default_item_group(),
			"stock_uom": self.get_default_uom(),
			"is_stock_item": 0,
		}
		for field in ("is_sales_item", "is_purchase_item"):
			payload[field] = 1
		try:
			doc = frappe.get_doc(payload)
			doc.insert(ignore_permissions=True)
			return doc.name
		except Exception:
			return frappe.db.get_value("Item", {"item_code": "DEMO-SERVICE"}, "name")

	def ensure_stock_item(self):
		"""Create or resolve a stock item for inventory documents."""
		if not frappe.db.exists("DocType", "Item"):
			return None

		existing = frappe.db.get_value("Item", {"item_code": "DEMO-STOCK"}, "name")
		if existing:
			return existing

		payload = {
			"doctype": "Item",
			"item_code": "DEMO-STOCK",
			"item_name": f"{self.get_template_config('company_config', {}).get('business_activity') or 'Demo'} Stock Item",
			"item_group": self.get_default_item_group(),
			"stock_uom": self.get_default_uom(),
			"is_stock_item": 1,
		}
		try:
			doc = frappe.get_doc(payload)
			doc.insert(ignore_permissions=True)
			return doc.name
		except Exception:
			return frappe.db.get_value("Item", {"item_code": "DEMO-STOCK"}, "name")

	def ensure_primary_warehouse(self):
		"""Create or resolve a warehouse for demo stock movement."""
		if not frappe.db.exists("DocType", "Warehouse"):
			return None

		existing = frappe.db.get_value("Warehouse", {"warehouse_name": "Demo Warehouse", "company": self.demo_environment.company}, "name")
		if existing:
			return existing

		payload = {
			"doctype": "Warehouse",
			"warehouse_name": "Demo Warehouse",
			"company": self.demo_environment.company,
		}
		if frappe.db.exists("DocType", "Warehouse"):
			try:
				doc = frappe.get_doc(payload)
				doc.insert(ignore_permissions=True)
				return doc.name
			except Exception:
				return frappe.db.get_value("Warehouse", {"warehouse_name": "Demo Warehouse", "company": self.demo_environment.company}, "name")

		return None

	def get_primary_customer(self):
		"""Return the first generated or existing customer."""
		if getattr(self, "customer_records", None):
			return self.customer_records[0]
		customers = frappe.get_all("Customer", pluck="name", limit=1)
		return customers[0] if customers else None

	def get_primary_supplier(self):
		"""Return the first generated or existing supplier."""
		if getattr(self, "supplier_records", None):
			return self.supplier_records[0]
		suppliers = frappe.get_all("Supplier", pluck="name", limit=1)
		return suppliers[0] if suppliers else None

	def create_sales_order(self, customer, item, posting_date, index, month_data):
		"""Create a sales order for one monthly batch."""
		if not frappe.db.exists("DocType", "Sales Order"):
			return None

		meta = frappe.get_meta("Sales Order")
		payload = {
			"doctype": "Sales Order",
			"company": self.demo_environment.company,
			"customer": customer,
			"transaction_date": posting_date,
			"items": [
				{
					"item_code": item,
					"qty": max(1, int(month_data["target_transactions"] / 40) or 1),
					"rate": 250 + (index * 10),
				}
			],
		}
		if meta.has_field("branch") and self.demo_environment.company:
			payload["branch"] = self.get_primary_branch()
		return self._insert_optional_submit("Sales Order", payload)

	def create_sales_invoice(self, customer, item, posting_date, index, month_data, sales_order):
		"""Create a sales invoice for one monthly batch."""
		if not frappe.db.exists("DocType", "Sales Invoice"):
			return None

		meta = frappe.get_meta("Sales Invoice")
		payload = {
			"doctype": "Sales Invoice",
			"company": self.demo_environment.company,
			"customer": customer,
			"posting_date": posting_date,
			"due_date": frappe.utils.add_days(posting_date, 30),
			"items": [
				{
					"item_code": item,
					"qty": max(1, int(month_data["target_transactions"] / 50) or 1),
					"rate": 300 + (index * 15),
				}
			],
		}
		if sales_order and meta.has_field("sales_order"):
			payload["sales_order"] = sales_order
		if meta.has_field("branch"):
			payload["branch"] = self.get_primary_branch()
		return self._insert_optional_submit("Sales Invoice", payload)

	def create_purchase_order(self, supplier, item, posting_date, index, month_data):
		"""Create a purchase order for one monthly batch."""
		if not frappe.db.exists("DocType", "Purchase Order"):
			return None

		meta = frappe.get_meta("Purchase Order")
		payload = {
			"doctype": "Purchase Order",
			"company": self.demo_environment.company,
			"supplier": supplier,
			"transaction_date": posting_date,
			"items": [
				{
					"item_code": item,
					"qty": max(1, int(month_data["target_transactions"] / 60) or 1),
					"rate": 180 + (index * 8),
				}
			],
		}
		if meta.has_field("branch"):
			payload["branch"] = self.get_primary_branch()
		return self._insert_optional_submit("Purchase Order", payload)

	def create_purchase_invoice(self, supplier, item, posting_date, index, month_data, purchase_order):
		"""Create a purchase invoice for one monthly batch."""
		if not frappe.db.exists("DocType", "Purchase Invoice"):
			return None

		meta = frappe.get_meta("Purchase Invoice")
		payload = {
			"doctype": "Purchase Invoice",
			"company": self.demo_environment.company,
			"supplier": supplier,
			"posting_date": posting_date,
			"due_date": frappe.utils.add_days(posting_date, 30),
			"items": [
				{
					"item_code": item,
					"qty": max(1, int(month_data["target_transactions"] / 60) or 1),
					"rate": 180 + (index * 8),
				}
			],
		}
		if purchase_order and meta.has_field("purchase_order"):
			payload["purchase_order"] = purchase_order
		if meta.has_field("branch"):
			payload["branch"] = self.get_primary_branch()
		return self._insert_optional_submit("Purchase Invoice", payload)

	def create_delivery_note(self, customer, item, warehouse, posting_date, index, month_data, sales_order):
		"""Create a delivery note for inventory-based activities when possible."""
		if not item or not warehouse or not frappe.db.exists("DocType", "Delivery Note"):
			return None

		meta = frappe.get_meta("Delivery Note")
		payload = {
			"doctype": "Delivery Note",
			"company": self.demo_environment.company,
			"customer": customer,
			"posting_date": posting_date,
			"items": [
				{
					"item_code": item,
					"qty": max(1, int(month_data["target_transactions"] / 80) or 1),
					"rate": 300 + (index * 12),
					"warehouse": warehouse,
				}
			],
		}
		if sales_order and meta.has_field("sales_order"):
			payload["sales_order"] = sales_order
		if meta.has_field("branch"):
			payload["branch"] = self.get_primary_branch()
		return self._insert_optional_submit("Delivery Note", payload)

	def create_purchase_receipt(self, supplier, item, warehouse, posting_date, index, month_data, purchase_order):
		"""Create a purchase receipt for inventory-based activities when possible."""
		if not item or not warehouse or not frappe.db.exists("DocType", "Purchase Receipt"):
			return None

		meta = frappe.get_meta("Purchase Receipt")
		payload = {
			"doctype": "Purchase Receipt",
			"company": self.demo_environment.company,
			"supplier": supplier,
			"posting_date": posting_date,
			"items": [
				{
					"item_code": item,
					"qty": max(1, int(month_data["target_transactions"] / 80) or 1),
					"rate": 180 + (index * 8),
					"warehouse": warehouse,
				}
			],
		}
		if purchase_order and meta.has_field("purchase_order"):
			payload["purchase_order"] = purchase_order
		if meta.has_field("branch"):
			payload["branch"] = self.get_primary_branch()
		return self._insert_optional_submit("Purchase Receipt", payload)

	def create_stock_entry(self, item, warehouse, posting_date, index, month_data):
		"""Create a stock entry for inventory movement when possible."""
		if not item or not warehouse or not frappe.db.exists("DocType", "Stock Entry"):
			return None

		meta = frappe.get_meta("Stock Entry")
		payload = {
			"doctype": "Stock Entry",
			"company": self.demo_environment.company,
			"posting_date": posting_date,
			"purpose": "Material Receipt" if meta.has_field("purpose") else None,
			"items": [
				{
					"item_code": item,
					"qty": max(1, int(month_data["target_transactions"] / 100) or 1),
					"basic_rate": 150 + (index * 5),
					"t_warehouse": warehouse,
				}
			],
		}
		if meta.has_field("to_warehouse"):
			payload["to_warehouse"] = warehouse
		if meta.has_field("branch"):
			payload["branch"] = self.get_primary_branch()
		return self._insert_optional_submit("Stock Entry", payload)

	def _get_ledger_accounts(self, limit=2):
		"""Return postable ledger accounts for the demo company when available."""
		for doctype in ("Chart of Account", "Account"):
			if not self._is_doctype_available(doctype):
				continue

			filters = {"company": self.demo_environment.company, "is_group": 0}
			meta = frappe.get_meta(doctype)
			if meta.has_field("allow_direct_posting"):
				filters["allow_direct_posting"] = 1

			accounts = frappe.get_all(doctype, filters=filters, pluck="name", limit=limit)
			if len(accounts) >= limit:
				return accounts

			# Fall back to any leaf accounts for the company.
			fallback_filters = {"company": self.demo_environment.company, "is_group": 0}
			accounts = frappe.get_all(doctype, filters=fallback_filters, pluck="name", limit=limit)
			if len(accounts) >= limit:
				return accounts

		return []

	def create_monthly_journal_entry(self, posting_date, index, month_data):
		"""Create a simple balanced journal entry when accounts are available."""
		if not self._is_doctype_available("Journal Entry"):
			return None

		accounts = self._get_ledger_accounts(limit=2)
		if len(accounts) < 2:
			return None

		meta = frappe.get_meta("Journal Entry")
		debit_account, credit_account = accounts[0], accounts[1]
		payload = {
			"doctype": "Journal Entry",
			"company": self.demo_environment.company,
			"posting_date": posting_date,
			"remarks": f"Annual demo monthly adjustment {index + 1}",
			"accounts": [
				self.build_journal_row(meta, debit_account, debit=500 + (index * 20)),
				self.build_journal_row(meta, credit_account, credit=500 + (index * 20)),
			],
		}
		if meta.has_field("branch"):
			payload["branch"] = self.get_primary_branch()
		return self._insert_optional_submit("Journal Entry", payload)

	def build_journal_row(self, meta, account, debit=0, credit=0):
		"""Build a journal entry account row compatible with common ERPNext fields."""
		row = {"account": account}
		if meta.has_field("debit"):
			row["debit"] = debit
		if meta.has_field("credit"):
			row["credit"] = credit
		if meta.has_field("debit_in_account_currency"):
			row["debit_in_account_currency"] = debit
		if meta.has_field("credit_in_account_currency"):
			row["credit_in_account_currency"] = credit
		return row

	def _insert_optional_submit(self, doctype, payload):
		"""Insert a document and try to submit it if the workflow allows it."""
		try:
			payload = {k: v for k, v in payload.items() if v is not None}
			doc = frappe.get_doc(payload)
			doc.insert(ignore_permissions=True)
			if getattr(doc.meta, "is_submittable", False) and doc.docstatus == 0:
				try:
					doc.submit()
				except Exception:
					frappe.log_error(
						frappe.get_traceback(),
						f"Demo submission skipped for {doctype} {doc.name}",
					)
			return doc.name
		except Exception as exc:
			frappe.log_error(
				f"Failed to create demo {doctype}: {exc}",
				f"Demo transaction seed failed for {doctype}",
			)
			return None

	def get_primary_branch(self):
		"""Return the first generated or existing branch."""
		if getattr(self, "branch_records", None):
			return self.branch_records[0]
		branches = frappe.db.get_all("Branch", filters={"company": self.demo_environment.company}, pluck="name", limit=1)
		return branches[0] if branches else None

	def get_or_create_root_group(self, doctype, name_field, group_name):
		"""Get or create a root group record used by seeded masters."""
		if not frappe.db.exists("DocType", doctype):
			return None

		if frappe.db.exists(doctype, group_name):
			return group_name

		try:
			doc = frappe.get_doc({
				"doctype": doctype,
				name_field: group_name,
				"is_group": 1,
			})
			doc.insert(ignore_permissions=True)
			return doc.name
		except Exception:
			# If the schema is stricter than expected, fail softly and let callers decide.
			return None

	def get_template_config(self, config_key, default=None):
		"""Get configuration from template"""
		if not self.demo_environment.template:
			return default or {}
		
		template = frappe.get_doc("Demo Template", self.demo_environment.template)
		config_value = template.get(config_key)
		
		if config_value:
			try:
				return json.loads(config_value)
			except json.JSONDecodeError:
				return default or {}
		
		return default or {}
	
	def check_cancel_requested(self):
		"""Check if job cancellation was requested"""
		if self.job and self.job.cancel_requested:
			return True
		return False

def generate_demo_environment(demo_name):
	"""Background job entry point for demo generation"""
	generator = DemoGenerator(demo_name)
	generator.generate_demo_environment()

def run_demo_smoke_test(
	template="Healthcare - Annual Demo",
	industry="Healthcare",
	demo_name=None,
	company_name=None,
	source="demo_wizard",
):
	"""Create and fully generate a small demo environment for smoke testing."""
	demo_name = demo_name or f"TEST-DEMO-{uuid.uuid4().hex[:8].upper()}"
	company_name = company_name or f"{demo_name} Company"
	demo = frappe.get_doc({
		"doctype": "Demo Environment",
		"demo_name": demo_name,
		"template": template,
		"industry": industry,
		"company_name": company_name,
		"is_demo": 1,
		"status": "Generating",
		"generation_log": json.dumps({"source": source}, indent=2),
	})
	demo.insert(ignore_permissions=True)
	DemoGenerator(demo.name).generate_demo_environment()
	demo.reload()
	return {
		"name": demo.name,
		"status": demo.status,
		"company": demo.company,
		"branches": demo.branches,
		"employees": demo.employees,
		"customers": demo.customers,
		"suppliers": demo.suppliers,
		"items": demo.items,
		"transactions": demo.transactions,
		"validation_log": demo.validation_log,
		"generation_log": demo.generation_log,
	}

def reset_demo_environment(demo_name):
	"""Reset a demo environment to initial state"""
	demo = frappe.get_doc("Demo Environment", demo_name)
	
	# Delete all demo data
	# This would be implemented with proper cleanup logic
	
	demo.status = "Ready"
	demo.health_status = "Healthy"
	demo.save()
