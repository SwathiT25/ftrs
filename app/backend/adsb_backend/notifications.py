import os
import logging
import httpx
from pathlib import Path
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

try:
    from . import alert_delivery
except ImportError:
    import alert_delivery

logger = logging.getLogger(__name__)

# Email recipient & SMS gateway settings (all from environment; SMTP loaded dynamically via alert_delivery)
ALERT_EMAIL_RECIPIENT = os.environ.get("ALERT_EMAIL_RECIPIENT", "")      # no built-in address: unset means no legacy direct e-mail

# SMS Gateway Settings
SMS_API_URL = os.environ.get("SMS_API_URL", "")
SMS_API_KEY = os.environ.get("SMS_API_KEY", "")
ALERT_MOBILE_RECIPIENT = os.environ.get("ALERT_MOBILE_RECIPIENT", "")

def _delivery_v2() -> bool:
    """With alert delivery v2 on, alert_delivery.py is the only sender of alert e-mail/SMS (per-user rules, audience, approvals)."""
    return os.environ.get("ADSB_ALERT_DELIVERY_V2", "false").strip().lower() in ("1", "true", "yes")


def send_email_alert(subject: str, body: str, recipient: str = ALERT_EMAIL_RECIPIENT):
    """Send an HTML email alert for critical non-Indian flight anomalies."""
    if _delivery_v2() or not recipient:
        return True
    cfg = alert_delivery.smtp_settings_from_env()
    if not cfg["host"] or not cfg["port"] or not cfg["user"] or not cfg["password"]:
        logger.info(f"[EMAIL SIMULATION] To: {recipient} | Subject: {subject} | Body: {body}")
        return True

    status = alert_delivery.send_mail(cfg, recipient, subject, body)
    if status == "sent":
        logger.info(f"✅ Email alert sent successfully to {recipient}")
        return True
    logger.error(f"❌ Failed to send email alert to {recipient} (status={status})")
    return False

def send_email_multi(subject: str, body: str, recipients) -> bool:
    """One HTML message to many recipients (Bcc), over a single SMTP session."""
    recipients = sorted({r.strip() for r in recipients if r and "@" in r})
    if not recipients:
        return False
    cfg = alert_delivery.smtp_settings_from_env()
    if not cfg["host"] or not cfg["port"] or not cfg["user"] or not cfg["password"]:
        logger.info(f"[EMAIL SIMULATION] To: {recipients} | Subject: {subject} | Body: {body}")
        return True
    status = alert_delivery.send_mail(cfg, cfg["user"], subject, body, recipients=recipients)
    if status == "sent":
        logger.info(f"Email alert sent to {len(recipients)} recipient(s)")
        return True
    logger.error(f"Failed to send targeted email alert (status={status})")
    return False


def dispatch_targeted_alert(subject: str, description: str, hex_code: str, flight_data: dict, recipients) -> None:
    """Email an alert to specific recipients (owner / admins / everyone). Runs on a worker thread: the poll loop must
    not wait on SMTP."""
    if _delivery_v2():
        return
    import threading
    flight_data = flight_data or {}
    callsign = flight_data.get("callsign") or flight_data.get("registration") or hex_code
    lat, lon = flight_data.get("lat"), flight_data.get("lon")
    pos = f"{lat:.4f}, {lon:.4f}" if isinstance(lat, (int, float)) and isinstance(lon, (int, float)) else "position n/a"
    html = (f"<html><body style='font-family:Arial,sans-serif'><h3>{subject}</h3>"
            f"<p><b>Aircraft:</b> {callsign} ({str(hex_code).upper()})</p><p><b>Position:</b> {pos}</p>"
            f"<p>{description}</p><hr/><p style='font-size:12px;color:#666'>Fortress ADS-B tracking - watchlist alert</p></body></html>")
    threading.Thread(target=send_email_multi, args=(subject, html, list(recipients)), daemon=True).start()


def send_sms_alert(message: str, recipient: str = ALERT_MOBILE_RECIPIENT):
    """Send an SMS alert for critical non-Indian flight anomalies via SMS Gateway."""
    if not SMS_API_URL:
        logger.info(f"[SMS SIMULATION] To: {recipient} | Message: {message}")
        return True

    try:
        payload = {
            "to": recipient,
            "message": message,
            "api_key": SMS_API_KEY
        }
        resp = httpx.post(SMS_API_URL, json=payload, timeout=5.0)
        if resp.status_code in (200, 201):
            logger.info(f"✅ SMS alert sent successfully to {recipient}")
            return True
        else:
            logger.error(f"❌ SMS gateway error {resp.status_code}: {resp.text}")
            return False
    except Exception as e:
        logger.error(f"❌ Failed to send SMS alert: {e}")
        return False

def dispatch_critical_alert(anomaly_type: str, description: str, hex_code: str, flight_data: dict = None, send_email: bool = True):
    """Dispatch multi-channel notifications (In-App, Email, SMS) for critical alerts."""
    if _delivery_v2():
        return
    flight_data = flight_data or {}
    callsign = flight_data.get("callsign") or flight_data.get("registration") or hex_code
    country = flight_data.get("reg_country") or "Foreign"
    lat = flight_data.get("lat")
    lon = flight_data.get("lon")
    pos_str = f"{lat:.4f}°N, {lon:.4f}°E" if lat and lon else "Unknown Position"

    subject = f"🚨 CRITICAL ALERT [{anomaly_type.upper()}]: {country} Aircraft {callsign}"
    
    html_body = f"""
    <html>
      <body style="font-family: Arial, sans-serif; background-color: #0f172a; color: #f8fafc; padding: 20px;">
        <div style="max-width: 600px; margin: 0 auto; background-color: #1e293b; border: 1px solid #ef4444; border-radius: 8px; padding: 20px;">
          <h2 style="color: #ef4444; margin-top: 0;">🚨 CRITICAL TACTICAL ALERT</h2>
          <p><strong>Rule Triggered:</strong> <span style="color: #fbbf24;">{anomaly_type.upper()}</span></p>
          <p><strong>Aircraft Callsign/Reg:</strong> {callsign} ({hex_code.upper()})</p>
          <p><strong>Country:</strong> {country}</p>
          <p><strong>Position:</strong> {pos_str}</p>
          <p><strong>Details:</strong> {description}</p>
          <hr style="border-color: #334155;" />
          <p style="font-size: 12px; color: #94a3b8;">Fortress NTTX Flight Tracking Pipeline - Automated Defense Monitor</p>
        </div>
      </body>
    </html>
    """

    print(f"\n[CRITICAL MULTI-CHANNEL DISPATCH] ======================", flush=True)
    print(f"| Rule: {anomaly_type} | Hex: {hex_code} | Target: {callsign} ({country})", flush=True)
    print(f"| Detail: {description}", flush=True)
    if send_email:
        print(f"| [EMAIL] Sending to {ALERT_EMAIL_RECIPIENT}...", flush=True)
        send_email_alert(subject, html_body)
    sms_text = f"CRITICAL ALERT [{anomaly_type.upper()}]: {country} flight {callsign} ({hex_code}). {description[:100]}"
    print(f"| [SMS] Sending to {ALERT_MOBILE_RECIPIENT}...", flush=True)
    print(f"========================================================\n", flush=True)
    send_sms_alert(sms_text)
