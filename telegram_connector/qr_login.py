"""Log in the Telegram account by scanning a QR code (User Account mode), no login code needed.

Telegram requires the connection that created the QR code to stay open until it is scanned, so a
background job holds it and the form polls the job's progress through the cache. Only a successful
scan replaces the stored session; it then stays until the account is logged in again.
"""

import asyncio
from io import BytesIO

import frappe
from pyqrcode import create as create_qr

from telegram_connector import sender

WAIT_SECONDS = 120
STATE_TTL = 300


def _key(user):
    return f"telegram_qr:{user}"


def _get(user):
    # Always read Redis: the other process (web or worker) changes this value
    return frappe.cache.get_value(_key(user), use_local_cache=False) or {}


def _put(user, attempt, status, **extra):
    """Write the progress of ``attempt``. False when it was cancelled or replaced by a newer one."""
    if _get(user).get("attempt") != attempt:
        return False
    frappe.cache.set_value(_key(user), {"attempt": attempt, "status": status, **extra}, expires_in_sec=STATE_TTL)
    return True


def _svg(url):
    stream = BytesIO()
    create_qr(url, error="M").svg(stream, scale=5, background="#ffffff", module_color="#000000")
    return stream.getvalue().decode()


@frappe.whitelist(methods=["POST"])
def start():
    frappe.only_for("System Manager")
    sender._creds(sender.settings())  # fail now, with a clear message, if api_id / api_hash are missing
    user, attempt = frappe.session.user, frappe.generate_hash(length=12)
    frappe.cache.set_value(_key(user), {"attempt": attempt, "status": "starting"}, expires_in_sec=STATE_TTL)
    frappe.enqueue("telegram_connector.qr_login.run", queue="short", timeout=WAIT_SECONDS + 60,
                   user=user, attempt=attempt)
    return attempt


@frappe.whitelist()
def status():
    frappe.only_for("System Manager")
    return _get(frappe.session.user)


@frappe.whitelist(methods=["POST"])
def cancel():
    frappe.only_for("System Manager")
    frappe.cache.delete_value(_key(frappe.session.user))


def run(user, attempt):
    """Background job: show QR codes until one is scanned, then store the session."""
    from telegram_connector.telegram_connector.doctype.notification_hub.notification_hub import _set, _set_secret

    if _get(user).get("attempt") != attempt:
        return
    try:
        s = sender.settings()
        api_id, api_hash = sender._creds(s)
        password = s.get_password("two_fa_password", raise_exception=False)
        done = sender.run_async(_login(api_id, api_hash, password, user, attempt))
        if not done:
            return
        session, who = done
        _set_secret("session_string", session)
        _set("account_status", who)
        frappe.db.commit()
        _put(user, attempt, "done", message=who)
    except frappe.ValidationError as e:
        _put(user, attempt, "error", message=str(e))
    except Exception as e:
        frappe.log_error(title="Telegram QR login")
        _put(user, attempt, "error", message=f"Telegram returned an error: {type(e).__name__}: {e}")


async def _login(api_id, api_hash, password, user, attempt):
    """(session, account name) after a successful scan, or None when the user cancelled."""
    from telethon.errors import SessionPasswordNeededError

    loop = asyncio.get_running_loop()
    deadline = loop.time() + WAIT_SECONDS
    client = await sender._connect(api_id, api_hash, "")
    try:
        qr = await client.qr_login()
        while loop.time() < deadline:
            if not _put(user, attempt, "waiting", svg=_svg(qr.url)):
                return None
            waiter = asyncio.ensure_future(qr.wait())  # ends when this QR code expires
            while not waiter.done():
                await asyncio.wait({waiter}, timeout=2)
                if _get(user).get("attempt") != attempt or loop.time() >= deadline:
                    waiter.cancel()
                    break
            try:
                await waiter
            except asyncio.CancelledError:
                break
            except asyncio.TimeoutError:
                await qr.recreate()
                continue
            except SessionPasswordNeededError:
                if not password:
                    raise frappe.ValidationError(
                        "This account has Two-Step Verification enabled. Please enter its password in the "
                        "Two Fa Password field, save, and scan again.")
                await client.sign_in(password=password)
            me = await client.get_me()
            return client.session.save(), f"{me.first_name or ''} ({me.phone})"
        if _get(user).get("attempt") != attempt:
            return None
        raise frappe.ValidationError("The QR code was not scanned in time. Please try again.")
    finally:
        await client.disconnect()
