import hmac
import frappe
from telegram_connector import sender


@frappe.whitelist(allow_guest=True, methods=["POST"])
def webhook():
    s = sender.settings()
    got = frappe.get_request_header("X-Telegram-Bot-Api-Secret-Token") or ""
    want = s.get_password("webhook_secret", raise_exception=False) or ""
    if not want or not hmac.compare_digest(got, want):
        frappe.local.response["http_status_code"] = 403
        return "forbidden"
    sender.process_update(frappe.parse_json(frappe.request.data))
    return "ok"


@frappe.whitelist()
def get_party_mobile(party_type, party):
    frappe.has_permission(party_type, "read", party, throw=True)
    meta = frappe.get_meta(party_type)
    for f in ("mobile_no", "mobile", "phone", "contact_mobile"):
        if meta.has_field(f):
            v = frappe.db.get_value(party_type, party, f)
            if v:
                return v


@frappe.whitelist()
def get_or_create_link(party_type, party):
    frappe.has_permission("Telegram Link", "create", throw=True)
    link = sender.find_link(party_type, party, None)
    if not link:
        link = sender.ensure_link(party_type, party, get_party_mobile(party_type, party))
    return link.name


@frappe.whitelist()
def get_enabled_channels():
    return sender.enabled_channels()


@frappe.whitelist()
def get_fields(doctype):
    """Fields of a DocType for the no-code pickers in Notification Hub."""
    frappe.has_permission("Notification Hub", "write", throw=True)
    skip = {"Section Break", "Column Break", "Tab Break", "HTML", "Button", "Table", "Table MultiSelect",
            "Image", "Fold", "Heading", "Attach Image", "Signature", "Geolocation"}
    std = [{"value": "name", "label": "ID (name)", "fieldtype": "Data"},
           {"value": "owner", "label": "Created By (owner)", "fieldtype": "Link"},
           {"value": "modified_by", "label": "Last Updated By (modified_by)", "fieldtype": "Link"},
           {"value": "docstatus", "label": "Document Status (docstatus: 0 Draft, 1 Submitted, 2 Cancelled)", "fieldtype": "Int"}]
    out = [{"value": f.fieldname, "label": f"{f.label or f.fieldname} ({f.fieldname})", "fieldtype": f.fieldtype}
           for f in frappe.get_meta(doctype).fields if f.fieldtype not in skip]
    return out + std


@frappe.whitelist()
def get_user_telegram_link(user):
    """Personal Telegram link a user opens once (Start) to receive User Alerts in Bot mode."""
    frappe.has_permission("Notification Hub", "write", throw=True)
    link = sender.ensure_link("User", user, frappe.db.get_value("User", user, "mobile_no"))
    return {"status": link.status, "deep_link": link.deep_link, "name": link.name}


@frappe.whitelist()
def get_preset(doctype):
    """Ready-made recipient fields + message for a new notification in Notification Hub."""
    frappe.has_permission("Notification Hub", "write", throw=True)
    from telegram_connector import presets

    return presets.get_preset(doctype)


@frappe.whitelist()
def preview_message(doctype, name, message):
    """Render a message template against a real document (Preview button)."""
    frappe.has_permission("Notification Hub", "write", throw=True)
    frappe.has_permission(doctype, "read", name, throw=True)
    sample = {"old_value": "(old value)", "new_value": "(new value)", "field_label": "(field)"}
    return frappe.render_template(message or "", sender.template_context(frappe.get_doc(doctype, name), sample))


def _pick_rule(doctype, channel):
    rules = [r for r in sender.settings().notifications
             if r.enabled and r.document_type == doctype and (r.channel or "Telegram") in (channel, "Both")]
    if rules:
        rules.sort(key=lambda r: r.event != "Submit")  # prefer the Submit notification
        return rules[0]
    if doctype == "Sales Invoice":
        # Nothing configured: fall back to the built-in default so the button works out of the box
        from telegram_connector import presets

        return frappe._dict(presets.get_preset("Sales Invoice"), title=None, print_format=None)
    frappe.throw(f"No enabled notification exists for {doctype}. Please add one in Notification Hub > Notifications.",
                 title="Notification Not Configured")


@frappe.whitelist()
def notify_customer(doctype, name, channel=None):
    """Notify Customer button: send the document now via Telegram, WhatsApp or both."""
    frappe.has_permission(doctype, "read", name, throw=True)
    enabled = sender.enabled_channels()
    if not enabled:
        frappe.throw("No messaging channel is enabled. Please enable Telegram or WhatsApp in Notification Hub.",
                     title="No Channel Enabled")
    if channel in (None, "", "Both"):
        targets = enabled
    elif channel in enabled:
        targets = [channel]
    else:
        frappe.throw(f"{channel} is not enabled. Please enable it in Notification Hub.", title="Channel Not Enabled")
    results = []
    for ch in targets:
        rule = _pick_rule(doctype, ch)
        for log in sender.process_rule(rule, doctype, name, force=True, channels=[ch], contact_only=True):
            st, err = frappe.db.get_value("Hub Message Log", log, ["status", "error"])
            results.append({"channel": ch, "status": st, "error": err, "log": log})
    return {"results": results}


@frappe.whitelist(methods=["POST"])
def send_group_message(reference_doctype, reference_name, message, kind="Notification", app_page=None, app_query=None):
    """Post a message about a document to the Telegram group (Notification Hub > Group Chat ID).

    Made for Server Scripts, e.g.
        frappe.call("telegram_connector.api.send_group_message", reference_doctype=doc.doctype,
                    reference_name=doc.name, message="...", kind="Trip ended",
                    app_page="trips", app_query="trip=" + doc.name)
    Only the configured group can be reached, and only about a document the user can read. The message
    is sent in the background once the current transaction is committed; it is logged in Hub Message
    Log and in the document's Activity timeline. app_page / app_query add a link to the logistics app.
    """
    from telegram_connector import group_messages as gm

    frappe.has_permission(reference_doctype, "read", reference_name, throw=True)
    if not sender.channel_enabled(gm.CHANNEL):
        return "disabled"
    chat_id = gm.group_id()
    if not chat_id:
        frappe.get_doc(reference_doctype, reference_name).add_comment(
            "Info",
            f"⚠️ <b>{frappe.utils.escape_html(kind)}</b> not sent via <b>{gm.CHANNEL}</b>: "
            "no Group Chat ID is set in Notification Hub.",
        )
        return "no group"
    text = str(message or "").strip()
    if app_page:
        text += f"\n\n{gm.app_link(app_page, app_query)}"
    frappe.enqueue(
        "telegram_connector.group_messages.send_to_group",
        queue="short",
        enqueue_after_commit=True,
        doctype=reference_doctype,
        name=reference_name,
        chat_id=chat_id,
        text=text[:4096],
        kind=kind,
        sent_by=frappe.session.user,
    )
    return "queued"
