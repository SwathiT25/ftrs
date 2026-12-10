import httpx
import os
import logging
import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from twilio.rest import Client
from dotenv import load_dotenv
load_dotenv(Path(__file__).resolve().parents[1] / ".env")

try:
    from . import alert_delivery
except ImportError:
    import alert_delivery

logger = logging.getLogger("email_alerts")

# Alert code labels for subject headings
ALERT_LABELS = {
    1: "Aircraft Behaviour Alert",
    2: "Aircraft Attack Alert",
    3: "Emergency Alert",
    4: "Communication Alert",
    5: "Restricted Airspace Alert",
    6: "VIP Fleet Movement Alert",
    7: "Pattern of Life Corridor Alert"
}

# Alert code color accents
ALERT_COLORS = {
    'CRITICAL': '#dc2626',
    'HIGH':     '#ea580c',
    'MEDIUM':   '#d97706',
    'LOW':      '#16a34a',
}

def map_anomaly_to_alert_code(anomaly_type: str) -> int:
    t = anomaly_type.lower()
    if "vip" in t:
        return 6
    elif "spatial" in t or "pol" in t or "corridor" in t:
        return 7
    elif "squawk" in t or "emergency" in t:
        return 3
    elif "boundary" in t or "restricted" in t or "violation" in t:
        return 5
    elif "attack" in t or "interception" in t or "parallel" in t:
        return 2
    elif "lost" in t or "communication" in t or "signal" in t:
        return 4
    else:
        # Default behavior or general kinematic changes
        return 1

async def send_critical_alert(conn, anomaly_type, description, hex_code, severity, model_predicted_reasoning=None):
    """
    Dispatches notifications using SMTP and Twilio based on alert preferences and approvals.
    Logs all attempts into the `sent_alerts_log` table.
    """
    # 1. Map anomaly to an Alert Code (1 to 5)
    alert_code = map_anomaly_to_alert_code(anomaly_type)
    alert_subject_label = ALERT_LABELS.get(alert_code, "Security Watch Alert")
    
    logger.info(f"Triggered alert dispatch for hex={hex_code}, type={anomaly_type} (Code={alert_code}, Severity={severity})")

    # 2. Load SMTP and Twilio settings from Environment or database fallback
    # All SMTP transport and credential defaults live in backend/.env; the
    # alert_settings DB row below can still override them per-deployment. Empty
    # defaults mean "not configured", which dispatch_email treats as skip-with-warning.
    smtp_cfg = alert_delivery.smtp_settings_from_env()

    twilio_sid = os.environ.get("TWILIO_ACCOUNT_SID", "")
    twilio_token = os.environ.get("TWILIO_AUTH_TOKEN", "")
    twilio_phone = os.environ.get("TWILIO_PHONE", "")

    webhook_url = None
    try:
        db_settings = await conn.fetchrow("SELECT smtp_server, smtp_port, smtp_user, smtp_password, webhook_url, twilio_account_sid, twilio_auth_token, twilio_phone FROM alert_settings WHERE id = 1")
        if db_settings:
            webhook_url = db_settings["webhook_url"]
            if db_settings["smtp_server"]:
                smtp_cfg["host"] = str(db_settings["smtp_server"]).strip()
            if db_settings["smtp_port"] and (db_settings["smtp_server"] or db_settings["smtp_user"] or not smtp_cfg["port"]):
                smtp_cfg["port"] = int(db_settings["smtp_port"])
            if db_settings["smtp_user"]:
                smtp_cfg["user"] = str(db_settings["smtp_user"]).strip()
            if db_settings["smtp_password"] and db_settings["smtp_password"] != "●●●●●●●●":
                smtp_cfg["password"] = db_settings["smtp_password"]

            # Twilio SMS settings from DB
            if db_settings["twilio_account_sid"]:
                twilio_sid = db_settings["twilio_account_sid"]
            if db_settings["twilio_auth_token"] and db_settings["twilio_auth_token"] != "●●●●●●●●":
                twilio_token = db_settings["twilio_auth_token"]
            if db_settings["twilio_phone"] and str(db_settings["twilio_phone"]).strip():
                twilio_phone = db_settings["twilio_phone"]
    except Exception as db_err:
        logger.warning(f"Could not load custom alert settings from database: {db_err}")

    # Build Alert Content & Model Predicted Reasoning
    if not model_predicted_reasoning or not str(model_predicted_reasoning).strip():
        model_predicted_reasoning = (
            f"Model telemetry evaluation indicates aircraft {hex_code} triggered a {anomaly_type.replace('_', ' ')} alert. "
            f"Kinematic envelope analysis: {description}"
        )

    severity_upper = severity.upper()
    sev_emoji = {
        'CRITICAL': '🔴',
        'HIGH':     '🟠',
        'MEDIUM':   '🟡',
        'LOW':      '🟢',
    }.get(severity_upper, '⚪')
    accent_color = ALERT_COLORS.get(severity_upper, '#6b7280')

    from datetime import datetime, timezone, timedelta
    now_utc = datetime.now(timezone.utc)
    timestamp_utc_str = now_utc.strftime('%d/%m/%Y %H:%M:%S UTC')
    now_ist = now_utc + timedelta(hours=5, minutes=30)
    timestamp_ist_str = now_ist.strftime('%d/%m/%Y %H:%M:%S IST')

    subject = f"[{sev_emoji} {severity_upper}] [{alert_subject_label.upper()}] {anomaly_type.upper()} — Hex {hex_code}"

    # Plain-text fallback
    plain_body = (
        f"{sev_emoji} AIRSPACE SURVEILLANCE REPORT\n"
        f"====================================\n"
        f"Severity Level           : {severity_upper}\n"
        f"Alert Code & Type        : Code {alert_code} — {alert_subject_label}\n"
        f"Anomaly Triggered        : {anomaly_type}\n"
        f"Aircraft Hex ID          : {hex_code}\n"
        f"Details                  : {description}\n"
        f"Model Predicted Reasoning: {model_predicted_reasoning}\n"
        f"Timestamp (UTC)          : {timestamp_utc_str}\n"
        f"Timestamp (IST)          : {timestamp_ist_str}\n"
        f"====================================\n"
        f"This is an automated notification. Please review the live dashboard."
    )

    # HTML email body with bold formatting
    urgency_line = {
        'CRITICAL': '<p style="color:#dc2626;font-weight:bold;font-size:15px;">⚠️ IMMEDIATE ACTION REQUIRED — CRITICAL THREAT DETECTED.</p>',
        'HIGH':     '<p style="color:#ea580c;font-weight:bold;">🔺 Elevated threat — High severity. Review the live dashboard promptly.</p>',
        'MEDIUM':   '<p style="color:#d97706;">Moderate anomaly detected — review when possible.</p>',
        'LOW':      '<p style="color:#16a34a;">Low-priority notice for situational awareness.</p>',
    }.get(severity_upper, '')

    html_body = f"""
    <html><body style="font-family:Arial,sans-serif;background:#0f0f13;color:#e2e8f0;margin:0;padding:0;">
    <div style="max-width:600px;margin:32px auto;background:#1a1a24;border-radius:12px;overflow:hidden;border:1px solid #2d2d3d;">
      <div style="background:{accent_color};padding:20px 28px;">
        <h1 style="margin:0;font-size:18px;color:#ffffff;letter-spacing:1px;">
          {sev_emoji} {severity_upper} — AIRSPACE SURVEILLANCE ALERT
        </h1>
        <p style="margin:4px 0 0;font-size:12px;color:rgba(255,255,255,0.8);">Sentinel Flight Tracking System · Automated Dispatch</p>
      </div>
      <div style="padding:28px;">
        {urgency_line}
        <table style="width:100%;border-collapse:collapse;margin-top:16px;">
          <tr style="border-bottom:1px solid #2d2d3d;">
            <td style="padding:10px 0;color:#94a3b8;font-size:12px;width:40%;">SEVERITY LEVEL</td>
            <td style="padding:10px 0;"><strong style="color:{accent_color};font-size:14px;">{severity_upper}</strong></td>
          </tr>
          <tr style="border-bottom:1px solid #2d2d3d;">
            <td style="padding:10px 0;color:#94a3b8;font-size:12px;">ALERT CODE &amp; TYPE</td>
            <td style="padding:10px 0;"><strong style="color:#e2e8f0;">Code {alert_code} — {alert_subject_label}</strong></td>
          </tr>
          <tr style="border-bottom:1px solid #2d2d3d;">
            <td style="padding:10px 0;color:#94a3b8;font-size:12px;">ANOMALY DETECTED</td>
            <td style="padding:10px 0;"><strong style="color:#f59e0b;">{anomaly_type.upper().replace('_', ' ')}</strong></td>
          </tr>
          <tr style="border-bottom:1px solid #2d2d3d;">
            <td style="padding:10px 0;color:#94a3b8;font-size:12px;">AIRCRAFT HEX ID</td>
            <td style="padding:10px 0;"><strong style="color:#60a5fa;font-family:monospace;font-size:15px;">{hex_code}</strong></td>
          </tr>
          <tr style="border-bottom:1px solid #2d2d3d;">
            <td style="padding:10px 0;color:#94a3b8;font-size:12px;vertical-align:top;">DETAILS</td>
            <td style="padding:10px 0;color:#e2e8f0;font-size:13px;"><strong>{description}</strong></td>
          </tr>
          <tr style="border-bottom:1px solid #2d2d3d;">
            <td style="padding:10px 0;color:#94a3b8;font-size:12px;vertical-align:top;">MODEL PREDICTED REASONING</td>
            <td style="padding:10px 0;color:#c084fc;font-size:13px;line-height:1.5;"><strong>🤖 {model_predicted_reasoning}</strong></td>
          </tr>
          <tr style="border-bottom:1px solid #2d2d3d;">
            <td style="padding:10px 0;color:#94a3b8;font-size:12px;">TIMESTAMP (UTC)</td>
            <td style="padding:10px 0;color:#e2e8f0;font-size:13px;">{timestamp_utc_str}</td>
          </tr>
          <tr>
            <td style="padding:10px 0;color:#94a3b8;font-size:12px;">TIMESTAMP (IST)</td>
            <td style="padding:10px 0;color:#38bdf8;font-size:13px;font-weight:bold;">{timestamp_ist_str}</td>
          </tr>
        </table>
        <div style="margin-top:24px;padding:14px;background:#0f0f13;border-radius:8px;border-left:3px solid {accent_color};">
          <p style="margin:0;font-size:11px;color:#64748b;">
            This is an automated security notification from the Sentinel ADS-B Flight Tracking System.
            Please log in to the live dashboard to review this anomaly and take appropriate action.
          </p>
        </div>
      </div>
    </div>
    </body></html>
    """

    # Helper to send HTML email via configured SMTP transport
    def dispatch_email(recipient_email, subj, html, plain):
        if not recipient_email or "@" not in str(recipient_email).strip():
            logger.warning(
                "Alert email skipped for invalid recipient email address: %s", recipient_email
            )
            return "skipped_invalid_email"
        if smtp_cfg["mailer"] and smtp_cfg["mailer"] != "smtp":
            logger.warning(
                "Alert email skipped for %s: unsupported MAIL_MAILER=%s", recipient_email, smtp_cfg["mailer"]
            )
            return "failed"
        if not smtp_cfg["host"] or not smtp_cfg["port"] or not smtp_cfg["user"] or not smtp_cfg["password"]:
            logger.warning(
                "Alert email skipped for %s: MAIL_HOST/MAIL_PORT/MAIL_USERNAME/MAIL_PASSWORD "
                "(or SENDER_EMAIL/APP_PASSWORD) are not set in backend/.env and no alert_settings row supplied them.",
                recipient_email,
            )
            return "failed"
        return alert_delivery.send_mail(smtp_cfg, recipient_email, subj, html, plain)

    # Helper helper to send Twilio SMS
    def dispatch_sms(recipient_phone, msg_body):
        if not recipient_phone:
            return "skipped"
        if not (twilio_sid and twilio_token and twilio_phone):
            logger.warning(
                "Alert SMS skipped: TWILIO_ACCOUNT_SID/AUTH_TOKEN/PHONE are not set in "
                "backend/.env and no alert_settings row supplied them."
            )
            return "skipped"
        clean_phone = str(recipient_phone).strip().replace(" ", "").replace("-", "").replace("(", "").replace(")", "")
        
        # Skip known dummy test numbers to conserve Twilio quota
        dummy_patterns = ["5550000", "1234567890", "00000000"]
        if any(pat in clean_phone for pat in dummy_patterns):
            logger.info(f"Skipping SMS to dummy test number: {clean_phone}")
            return "skipped_dummy"

        if not clean_phone.startswith("+"):
            if len(clean_phone) == 10:
                clean_phone = "+91" + clean_phone
            elif len(clean_phone) == 12 and clean_phone.startswith("91"):
                clean_phone = "+" + clean_phone
            else:
                clean_phone = "+" + clean_phone

        # Severity-aware SMS prefix
        sev_sms = {
            'CRITICAL': '🔴 CRITICAL',
            'HIGH':     '🟠 HIGH',
            'MEDIUM':   '🟡 MEDIUM',
            'LOW':      '🟢 LOW',
        }.get(severity_upper, severity_upper)
        sms_text = (
            f"{sev_sms} ADSB ALERT (Code {alert_code}): {anomaly_type} detected on {hex_code}."
            f" Severity: {severity_upper}. {description[:80] + '...' if len(description) > 80 else description}"
        )
        try:
            client = Client(twilio_sid, twilio_token)
            client.messages.create(
                body=sms_text,
                from_=twilio_phone,
                to=clean_phone
            )
            logger.info(f"Twilio SMS dispatched successfully to {clean_phone}")
            return "sent"
        except Exception as err:
            err_str = str(err)
            if "50 daily messages limit" in err_str or "429" in err_str:
                logger.warning(f"Twilio daily quota limit reached (50/day) for {clean_phone}")
                return "quota_exceeded"
            logger.error(f"Twilio SMS dispatch failure to {clean_phone}: {err}")
            return "failed"

    # 3. Dispatch to Manual Alert Recipients (External Contacts - assumed pre-approved)
    processed_emails = set()
    processed_phones = set()
    try:
        external_recipients = await conn.fetch("SELECT name, email, phone FROM alert_recipients")
        for rec in external_recipients:
            name = rec["name"]
            email = rec["email"]
            phone = rec["phone"]
            
            if email and email not in processed_emails:
                try:
                    status = await asyncio.to_thread(dispatch_email, email, subject, html_body, plain_body)
                    if status == "sent":
                        processed_emails.add(email)
                    await conn.execute(
                        """
                        INSERT INTO sent_alerts_log (user_id, alert_code, channel, recipient_address, subject, message, status)
                        VALUES (NULL, $1, 'email', $2, $3, $4, $5)
                        """,
                        alert_code, email, subject, plain_body, status
                    )
                except Exception as e:
                    logger.error(f"Email dispatch error for {email}: {e}")
            
            if phone:
                clean_p = str(phone).strip()
                if clean_p not in processed_phones:
                    try:
                        status = await asyncio.to_thread(dispatch_sms, phone, description)
                        if status == "sent":
                            processed_phones.add(clean_p)
                        await conn.execute(
                            """
                            INSERT INTO sent_alerts_log (user_id, alert_code, channel, recipient_address, subject, message, status)
                            VALUES (NULL, $1, 'sms', $2, NULL, $3, $4)
                            """,
                            alert_code, phone, description, status
                        )
                    except Exception as e:
                        logger.error(f"SMS dispatch error for {phone}: {e}")
    except Exception as ext_err:
        logger.error(f"Failed to process external manual recipients: {ext_err}")

    # 4. Dispatch to Registered Users based on LIVE selected alert preferences & approvals
    try:
        registered_users = await conn.fetch(
            """
            SELECT u.id, u.email, u.phone_number, 
                   COALESCE(p.email_alerts_approved, TRUE) as email_alerts_approved, 
                   COALESCE(p.sms_alerts_approved, TRUE) as sms_alerts_approved
            FROM users u
            LEFT JOIN user_alert_preferences p ON u.id = p.user_id
            WHERE u.is_approved = TRUE
            """
        )
        for u in registered_users:
            user_id = u["id"]
            user_email = u["email"]
            user_phone = u["phone_number"]
            email_approved = u["email_alerts_approved"]
            sms_approved = u["sms_alerts_approved"]
            
            # Send Email ONLY if live preference email_alerts_approved IS TRUE
            if user_email and email_approved and user_email not in processed_emails:
                try:
                    status = await asyncio.to_thread(dispatch_email, user_email, subject, html_body, plain_body)
                    if status == "sent":
                        processed_emails.add(user_email)
                    await conn.execute(
                        """
                        INSERT INTO sent_alerts_log (user_id, alert_code, channel, recipient_address, subject, message, status)
                        VALUES ($1, $2, 'email', $3, $4, $5, $6)
                        """,
                        user_id, alert_code, user_email, subject, plain_body, status
                    )
                except Exception as e:
                    logger.error(f"User email dispatch error for {user_email}: {e}")

            # Send SMS ONLY if live preference sms_alerts_approved IS TRUE
            if user_phone and sms_approved:
                clean_u_p = str(user_phone).strip()
                if clean_u_p not in processed_phones:
                    try:
                        status = await asyncio.to_thread(dispatch_sms, user_phone, description)
                        if status == "sent":
                            processed_phones.add(clean_u_p)
                        await conn.execute(
                            """
                            INSERT INTO sent_alerts_log (user_id, alert_code, channel, recipient_address, subject, message, status)
                            VALUES ($1, $2, 'sms', $3, NULL, $4, $5)
                            """,
                            user_id, alert_code, user_phone, description, status
                        )
                    except Exception as e:
                        logger.error(f"User SMS dispatch error for {user_phone}: {e}")
    except Exception as usr_err:
        logger.error(f"Failed to process registered users notifications: {usr_err}")

    # (No hard-coded fallback addresses or phone numbers: recipients come only from user settings and approved extra addresses.)

    # 5. Discord/Webhook Notification
    if webhook_url:
        try:
            sev_colour = {
                'CRITICAL': 16711680,   # Red
                'HIGH':     16744448,   # Orange
                'MEDIUM':   16776960,   # Yellow
                'LOW':      65280,      # Green
            }.get(severity_upper, 16777215)  # default white
            payload = {
                "username": "Sentinel Surveillance Bot",
                "embeds": [{
                    "title": f"{sev_emoji} {severity_upper} ALERT — Code {alert_code}: {alert_subject_label}",
                    "description": f"**Hex:** `{hex_code}`\n**Anomaly:** {anomaly_type}\n**Details:** {description}",
                    "color": sev_colour,
                    "footer": {"text": f"Detected at {datetime.now(timezone.utc).astimezone(timezone(timedelta(hours=5, minutes=30))).strftime('%d/%m/%Y %H:%M:%S')} IST"},
                }]
            }
            async with httpx.AsyncClient() as client:
                await client.post(webhook_url, json=payload, timeout=5.0)
        except Exception as web_err:
            logger.error(f"Webhook dispatch failed: {web_err}")
