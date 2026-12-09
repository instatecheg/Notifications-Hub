"""Post a message about a document to the Telegram group (Notification Hub > Group Chat ID).

Nothing here runs by itself: Server Scripts call telegram_connector.api.send_group_message.
Every send is logged in Hub Message Log and written to the document's Activity timeline.
"""

import frappe
from frappe.utils import escape_html, get_url

from telegram_connector import sender

CHANNEL = "Telegram"
APP_PATH = "/logistics"
LOCAL_HOSTS = ("localhost", "127.0.0.1", "0.0.0.0", "::1")


def site_url():
	"""Address of this installation: the domain of the current request (behind a reverse proxy:
	X-Forwarded-Host / X-Forwarded-Proto, loopback skipped), else Frappe's own address."""
	request = getattr(frappe.local, "request", None)
	if request:
		host = (frappe.get_request_header("X-Forwarded-Host") or request.host or "").split(",")[0].strip()
		if host and host.split(":")[0].strip("[]") not in LOCAL_HOSTS:
			proto = (frappe.get_request_header("X-Forwarded-Proto") or request.scheme or "http").split(",")[0].strip()
			return f"{proto}://{host}"
	return get_url().rstrip("/")


def app_link(page, query=None, base_url=None):
	"""Logistics app link on this site's domain, e.g. app_link("trips", "trip=MAT-DT-...")."""
	url = f"{(base_url or site_url()).rstrip('/')}{APP_PATH}/{page}"
	return f"{url}?{query}" if query else url


def group_id():
	# deliver() sends to a group chat id in both modes: by the bot (Bot mode) or by the logged-in
	# account (User Account mode, which must be a member of the group)
	s = sender.settings()
	if not s.enabled:
		return ""
	return (s.get("group_chat_id") or "").strip()


def send_to_group(doctype, name, chat_id, text, kind="Notification", sent_by=None):
	log = frappe.get_doc({
		"doctype": "Hub Message Log",
		"status": "Queued",
		"channel": CHANNEL,
		"reference_doctype": doctype,
		"reference_name": name,
		"chat_id": chat_id,
		"message": text,
		"attach_print": 0,
	}).insert(ignore_permissions=True)
	frappe.db.commit()
	sender.deliver(log.name, notify=False)
	status, error = frappe.db.get_value("Hub Message Log", log.name, ["status", "error"])
	_log_activity(doctype, name, chat_id, kind, status, error, text, sent_by)


def _log_activity(doctype, name, chat_id, kind, status, error, text, sent_by):
	try:
		sender_name = frappe.db.get_value("User", sent_by, "full_name") or sent_by or "System"
		icon = {"Sent": "✅"}.get(status, "❌")
		head = f"{icon} <b>{escape_html(kind)}</b> sent to Telegram group <b>{escape_html(chat_id)}</b> " \
			f"via <b>{CHANNEL}</b>: <b>{escape_html(status or '-')}</b><br>" \
			f"By: {escape_html(sender_name)}"
		if error:
			head += f"<br>Reason: {escape_html(error).replace(chr(10), '<br>')}"
		body = escape_html(text).replace("\n", "<br>")
		frappe.get_doc(doctype, name).add_comment("Info", f"{head}<br><br>{body}")
	except Exception:
		frappe.log_error(title="Telegram: group message activity", message=frappe.get_traceback())
