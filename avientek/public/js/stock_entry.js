// #0631 (Jithin): "Void this Draft" on Stock Entry, same as Delivery Note.
// Draft Stock Entries cannot be cancelled (only submitted ones can) and
// Stock Users cannot delete, so a draft can be voided instead: it keeps
// its number, shows red "Cancelled (Voided Draft)", and is locked.
// Server rules: avientek.events.stock_entry_void.
frappe.ui.form.on("Stock Entry", {
	refresh(frm) {
		if (frm.doc.custom_is_void) {
			frm.page.set_indicator(__("Cancelled (Voided Draft)"), "red");
			frm.disable_save();
			frm.set_read_only();
			frm.page.clear_custom_actions && frm.page.clear_custom_actions();
			frm.clear_custom_buttons();
			frm.set_intro(
				__("This draft was voided on {0} by {1}. Reason: {2}", [
					frappe.datetime.str_to_user(frm.doc.custom_voided_on) || "",
					frm.doc.custom_voided_by || "",
					frappe.utils.escape_html(frm.doc.custom_void_reason || ""),
				]),
				"red"
			);
			return;
		}

		if (frm.doc.docstatus === 0 && !frm.is_new()) {
			frm.add_custom_button(
				__("Void this Draft"),
				() => {
					frappe.prompt(
						[{ label: __("Reason"), fieldname: "reason", fieldtype: "Small Text", reqd: 1 }],
						(values) => {
							frappe.call({
								method: "avientek.events.stock_entry_void.void_draft",
								args: { name: frm.doc.name, reason: values.reason },
								freeze: true,
								callback() {
									frm.reload_doc();
									frappe.show_alert(
										{ message: __("Stock Entry voided. It keeps its number for audit and can no longer be edited or submitted."), indicator: "orange" },
										7
									);
								},
							});
						},
						__("Void this Draft Stock Entry"),
						__("Void")
					);
				},
				__("Actions")
			);
		}
	},
});
