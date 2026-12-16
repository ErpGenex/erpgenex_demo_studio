frappe.pages["demo_studio_check"].on_page_load = function (wrapper) {
	var page = frappe.ui.make_app_page({
		parent: wrapper,
		title: __("Demo Studio Installation Check"),
		single_column: true,
	});
	page.main.html('<div class="text-muted">' + __("Checking installation…") + "</div>");

	frappe.call({
		method: "erpgenex_demo_studio.check_installation.check_demo_studio_installation",
		callback: function (r) {
			var res = r.message || {};
			var rows = "";
			Object.keys(res).forEach(function (k) {
				var v = res[k];
				var disp = typeof v === "object" ? JSON.stringify(v) : String(v);
				var ok = v === true || (v && v.exists);
				rows +=
					"<tr><td>" + frappe.utils.escape_html(k) + "</td><td>" +
					frappe.utils.escape_html(disp) + "</td><td>" +
					(ok ? '<span class="label label-success">OK</span>' : '<span class="label label-warning">Check</span>') +
					"</td></tr>";
			});
			page.main.html(
				'<table class="table table-bordered"><thead><tr><th>' + __("Check") + "</th><th>" + __("Result") + "</th><th></th></tr></thead><tbody>" +
				rows + "</tbody></table>"
			);
		},
		error: function () {
			page.main.html('<p class="text-danger">' + __("Installation check failed.") + "</p>");
		},
	});
};
