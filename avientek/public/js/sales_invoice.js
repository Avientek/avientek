// The UAE e-invoice app asks "Is this an export?" on submit for every billing
// address outside the UAE, in every company. Its Save is refused while no
// e-invoicing provider is enabled, so the invoice could not be submitted.
// Ask only for UAE companies with a provider enabled.
function limit_uae_scenario_popup() {
    const scenario = window.qcs_uae_einvoice && window.qcs_uae_einvoice.scenario;
    if (!scenario || !scenario.collect || scenario.collect.limited) return;

    const ask = scenario.collect;
    scenario.collect = async function(frm) {
        const company = await frappe.db.get_value("Company", frm.doc.company, "country");
        const country = company && company.message && company.message.country;
        if (country && country !== "United Arab Emirates") return true;

        const summary = await frappe.call({
            method: "qcs_uae_einvoice.einvoice.data.get_form_summary",
            args: { reference_doctype: frm.doctype, reference_name: frm.doc.name },
        });
        if (summary && summary.message && !summary.message.provider_enabled) return true;

        return ask(frm);
    };
    scenario.collect.limited = true;
}

frappe.ui.form.on('Sales Invoice', {
    refresh: function(frm) {
        limit_uae_scenario_popup();

        if (frm.doc.docstatus === 1) {
            frm.add_custom_button("Payment Request Form", function() {
                frappe.model.open_mapped_doc({
                    method: "avientek.events.sales_invoice.create_payment_request",
                    frm: frm
                });
            }, "Create");
        }
    },

    // ── Client Script: "Sales Invoice" - filter customer by company ──
    company: function(frm) {
        frappe.call({
            "method": "avientek.api.filtered_parties.get_filtered_customers",
            "args": {
                'company': frm.doc.company
            },
            callback: function(r) {
                if (r.message) {
                    frm.set_query("customer", function() {
                        return {
                            "filters": {
                                'name': ['in', r.message]
                            }
                        };
                    });
                }
            }
        });
    },

    setup: function(frm) {
        if (frm.doc.company) {
            frappe.call({
                "method": "avientek.api.filtered_parties.get_filtered_customers",
                "args": {
                    'company': frm.doc.company
                },
                callback: function(r) {
                    if (r.message) {
                        frm.set_query("customer", function() {
                            return {
                                "filters": {
                                    'name': ['in', r.message]
                                }
                            };
                        });
                    }
                }
            });
        }
    },

    // ── Client Script: "Sales Invoice" - auto share with sales team ──
    after_save: async function(frm) {
        if (!frm.doc.sales_team || frm.doc.sales_team.length === 0) return;

        const salesPersons = frm.doc.sales_team
            .map(row => row.sales_person)
            .filter(Boolean);

        if (salesPersons.length === 0) return;

        let allSalesPersons = new Set(salesPersons);

        await Promise.all(salesPersons.map(sp => {
            return frappe.db.get_value('Sales Person', sp, 'parent_sales_person')
                .then(res => {
                    if (res && res.message && res.message.parent_sales_person) {
                        allSalesPersons.add(res.message.parent_sales_person);
                    }
                });
        }));

        frappe.call({
            method: "frappe.client.get_list",
            args: {
                doctype: "User Permission",
                filters: {
                    allow: "Sales Person",
                    for_value: ["in", Array.from(allSalesPersons)]
                },
                fields: ["user"],
                limit_page_length: 100
            },
            callback: function(res) {
                if (!res.message || res.message.length === 0) return;

                const users = [...new Set(res.message.map(r => r.user))];

                users.forEach(user => {
                    frappe.call({
                        method: "frappe.client.get_list",
                        args: {
                            doctype: "DocShare",
                            filters: {
                                user: user,
                                share_doctype: frm.doc.doctype,
                                share_name: frm.doc.name
                            },
                            limit_page_length: 1
                        },
                        callback: function(res) {
                            if (res.message && res.message.length > 0) return;
                            frappe.call({
                                method: "frappe.client.insert",
                                args: {
                                    doc: {
                                        doctype: "DocShare",
                                        user: user,
                                        share_doctype: frm.doc.doctype,
                                        share_name: frm.doc.name,
                                        read: 1,
                                        write: 1,
                                        share: 1,
                                        submit: 1
                                    }
                                }
                            });
                        }
                    });
                });
            }
        });
    }
});
