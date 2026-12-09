app_name = "telegram_connector"
app_title = "Telegram Connector"
app_publisher = "Shiftits"
app_description = "Send ERPNext notifications to customers via Telegram"
app_email = "erpnxtdeveloper678@gmail.com"
app_license = "MIT"
required_apps = ["frappe"]

doctype_js = {
    # Telegram Link button (linking a customer's Telegram account)
    "Customer": "public/js/customer.js",
    # Notify Customer button - switched off
    # "Sales Invoice": "public/js/sales_invoice.js",
}

_h = "telegram_connector.events.handle"

# The app sends nothing by itself. Every Telegram / WhatsApp message comes from:
# - Notification Hub: the Notifications and User Alerts you set up there (events.handle,
#   sender.forward_system_notification, sender.run_date_rules) - only the enabled rows are sent;
# - Server Scripts that call telegram_connector.api.send_group_message (posts to the Hub's Group Chat ID).
doc_events = {
    "*": {"after_insert": _h, "on_update": _h, "on_update_after_submit": _h, "on_submit": _h, "on_cancel": _h},
    "Notification Log": {"after_insert": "telegram_connector.sender.forward_system_notification"},
}

fixtures = [
    {"dt": "Role", "filters": [["name", "=", "Document"]]},
]

scheduler_events = {
    "cron": {"* * * * *": ["telegram_connector.sender.poll_updates"]},
    "daily": ["telegram_connector.sender.cleanup_public_pdfs", "telegram_connector.sender.run_date_rules"],
}
