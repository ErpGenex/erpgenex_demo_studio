/* Demo Quick Seed — pick company → branch → activity, seed or purge demo data. */
(function () {
	"use strict";

	const API = "erpgenex_demo_studio.demo_studio.api.demo_quick_api";

	frappe.pages["demo_quick_seed"].on_page_load = function (wrapper) {
		const page = frappe.ui.make_app_page({
			parent: wrapper,
			title: __("Demo Quick Seed"),
			single_column: true,
		});

		page.main.html(`
			<div class="dqs" style="max-width: 720px; margin: 24px auto; padding: 0 16px;">
				<div class="dqs-card" style="background:#fff;border:1px solid var(--border-color,#d1d8dd);border-radius:12px;padding:24px;">
					<h4 style="margin:0 0 4px;">${__("بيانات تجريبية سريعة")}</h4>
					<p class="text-muted" style="margin:0 0 20px;">
						${__("اختر الشركة والفرع والنشاط ثم اضغط زر واحد — بدون نماذج أو خطوات.")}
					</p>

					<div class="row" style="row-gap:12px;">
						<div class="col-sm-4">
							<label class="small text-muted">${__("الشركة / Company")}</label>
							<select id="dqs-company" class="form-control"></select>
						</div>
						<div class="col-sm-4">
							<label class="small text-muted">${__("الفرع / Branch")}</label>
							<select id="dqs-branch" class="form-control" disabled></select>
						</div>
						<div class="col-sm-4">
							<label class="small text-muted">${__("النشاط / Activity")}</label>
							<select id="dqs-activity" class="form-control" disabled></select>
						</div>
					</div>

					<div style="margin-top:24px; display:flex; gap:12px; flex-wrap:wrap;">
						<button id="dqs-seed" class="btn btn-primary btn-lg">
							${__("توليد البيانات التجريبية")}
						</button>
						<button id="dqs-purge" class="btn btn-danger btn-lg">
							${__("حذف كل البيانات التجريبية")}
						</button>
					</div>

					<div id="dqs-status" style="margin-top:20px;"></div>
					<pre id="dqs-log" class="small" style="margin-top:12px; background:#f7f7f7; border-radius:8px; padding:12px; display:none; max-height:280px; overflow:auto; direction:ltr; text-align:left;"></pre>
				</div>
			</div>
		`);

		const $company = page.main.find("#dqs-company");
		const $branch = page.main.find("#dqs-branch");
		const $activity = page.main.find("#dqs-activity");
		const $seed = page.main.find("#dqs-seed");
		const $purge = page.main.find("#dqs-purge");
		const $status = page.main.find("#dqs-status");
		const $log = page.main.find("#dqs-log");

		let options = { companies: [], branches_by_company: {}, activities_by_branch: {} };

		function log(html) {
			$log.show().text(typeof html === "string" ? html : JSON.stringify(html, null, 2));
		}

		function status(html, kind) {
			const cls = kind === "err" ? "alert-danger" : kind === "ok" ? "alert-success" : "alert-info";
			$status.html(`<div class="alert ${cls} mb-0">${html}</div>`);
		}

		function scope() {
			return {
				company: $company.val(),
				branch: $branch.val(),
				activity: $activity.val(),
			};
		}

		function refreshStatus() {
			const s = scope();
			if (!s.company) return;
			frappe.call({
				method: `${API}.demo_data_status`,
				args: { company: s.company, branch: s.branch || undefined, activity: s.activity || undefined },
				callback(r) {
					if (r.message) {
						const d = r.message;
						const total = Object.values(d).reduce((a, b) => a + b, 0);
						$status.html(total
							? `<div class="alert alert-warning mb-0">${__("بيانات تجريبية موجودة:")} ${total} — ${__("يمكن حذفها بالزر الأحمر")}</div>`
							: `<div class="alert alert-light mb-0 border">${__("لا توجد بيانات تجريبية في هذا النطاق")}</div>`);
					}
				},
			});
		}

		function fillBranches() {
			const co = $company.val();
			$branch.empty().prop("disabled", true);
			$activity.empty().prop("disabled", true);
			if (!co) return;
			const rows = options.branches_by_company[co] || [];
			$branch.append(`<option value="">${__("— كل الفروع —")}</option>`);
			rows.forEach((b) => $branch.append(`<option value="${frappe.utils.escape_html(b.name)}">${frappe.utils.escape_html(b.label)}</option>`));
			$branch.prop("disabled", false);
		}

		function fillActivities() {
			const br = $branch.val();
			$activity.empty().prop("disabled", true);
			if (!br) return;
			const rows = options.activities_by_branch[br] || [];
			$activity.append(`<option value="">${__("— كل الأنشطة —")}</option>`);
			rows.forEach((a) => $activity.append(`<option value="${frappe.utils.escape_html(a.name)}">${frappe.utils.escape_html(a.label)}</option>`));
			$activity.prop("disabled", rows.length === 0);
		}

		$company.on("change", () => { fillBranches(); fillActivities(); refreshStatus(); });
		$branch.on("change", () => { fillActivities(); refreshStatus(); });
		$activity.on("change", refreshStatus);

		$seed.on("click", () => {
			const s = scope();
			if (!s.company || !s.branch || !s.activity) {
				status(`${__("اختر الشركة والفرع والنشاط أولاً")}`, "err");
				return;
			}
			$seed.prop("disabled", true);
			status(`${__("جارٍ توليد البيانات التجريبية…")}`);
			frappe.call({
				method: `${API}.seed_demo_data`,
				type: "POST",
				args: s,
				freeze: true,
				freeze_message: __("Generating demo data…"),
				callback(r) {
					$seed.prop("disabled", false);
					if (r.exc) { status(`${__("فشل التوليد")}`, "err"); return; }
					const c = r.message.created || {};
					log(r.message);
					status(`✅ ${__("تم!")} — ${__("عملاء")}: ${(c.customers||[]).length}، ${__("موردون")}: ${(c.suppliers||[]).length}، ${__("منتجات")}: ${(c.items||[]).length}، ${__("موظفون")}: ${(c.employees||[]).length}` +
						(c.scope ? ` — ${__("مخازن")}: ${c.scope.warehouses}، ${__("حسابات")}: ${c.scope.gl_accounts}` : ""), "ok");
					refreshStatus();
				},
			});
		});

		$purge.on("click", () => {
			const s = scope();
			frappe.confirm(
				__("سيتم حذف كل السجلات التي تبدأ بـ DEMO- داخل النطاق المحدد (أو كل البيانات التجريبية إذا لم تختر فرعاً/نشاطاً). متابعة؟"),
				() => {
					$purge.prop("disabled", true);
					frappe.call({
						method: `${API}.purge_demo_data`,
						type: "POST",
						args: s,
						freeze: true,
						freeze_message: __("Purging demo data…"),
						callback(r) {
							$purge.prop("disabled", false);
							if (r.exc) { status(`${__("فشل الحذف")}`, "err"); return; }
							log(r.message);
							const d = r.message.deleted || {};
							const total = Object.values(d).reduce((a, b) => a + b, 0);
							status(`🗑 ${__("تم حذف")}: ${total} ${__(("سجل"))}`, "ok");
							refreshStatus();
						},
					});
				}
			);
		});

		frappe.call({
			method: `${API}.get_scope_options`,
			callback(r) {
				if (r.message) {
					options = r.message;
					$company.append(`<option value="">${__("— اختر الشركة —")}</option>`);
					options.companies.forEach((co) =>
						$company.append(`<option value="${frappe.utils.escape_html(co)}">${frappe.utils.escape_html(co)}</option>`)
					);
				}
			},
		});
	};
})();
