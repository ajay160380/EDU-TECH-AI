import logging
import re
import requests
from django.conf import settings

logger = logging.getLogger(__name__)


def normalize_indian_phone(raw_phone: str) -> str | None:
    """
    Validate and normalize an Indian mobile number to '+91XXXXXXXXXX'.
    Accepts '9876543210', '09876543210', '919876543210', '+919876543210',
    including spaces or hyphens. Returns None if invalid.
    """
    if not raw_phone:
        return None
    digits = re.sub(r'[\s\-\(\)]+', '', raw_phone.strip())
    if digits.startswith('+91'):
        digits = digits[3:]
    elif digits.startswith('91') and len(digits) == 12:
        digits = digits[2:]
    elif digits.startswith('0') and len(digits) == 11:
        digits = digits[1:]

    if re.fullmatch(r'[6-9]\d{9}', digits):
        return f'+91{digits}'
    return None


class BaseSMSProvider:
    def send_otp(self, phone_number: str, otp: str, purpose: str = 'login') -> tuple[bool, str]:
        raise NotImplementedError


class ConsoleSMSProvider(BaseSMSProvider):
    """Development SMS provider that logs the OTP to the server console."""

    def send_otp(self, phone_number: str, otp: str, purpose: str = 'login') -> tuple[bool, str]:
        banner = (
            f"\n{'=' * 52}\n"
            f"  [EduTech AI DEV SMS] Purpose: {purpose.upper()}\n"
            f"  To:  {phone_number}\n"
            f"  OTP: {otp}  (valid for 5 minutes)\n"
            f"{'=' * 52}\n"
        )
        print(banner, flush=True)
        logger.info("DEV SMS OTP sent to %s (%s)", phone_number, purpose)
        return True, "OTP sent (dev console)."


class TwilioSMSProvider(BaseSMSProvider):
    """Twilio REST API SMS provider."""

    def __init__(self, account_sid: str, auth_token: str, from_number: str):
        self.account_sid = account_sid
        self.auth_token = auth_token
        self.from_number = from_number

    def send_otp(self, phone_number: str, otp: str, purpose: str = 'login') -> tuple[bool, str]:
        url = f"https://api.twilio.com/2010-04-01/Accounts/{self.account_sid}/Messages.json"
        body = f"Your EduTech AI verification code is {otp}. Valid for 5 minutes. Do not share this code."
        try:
            resp = requests.post(
                url,
                data={'From': self.from_number, 'To': phone_number, 'Body': body},
                auth=(self.account_sid, self.auth_token),
                timeout=10,
            )
            if 200 <= resp.status_code < 300:
                return True, "OTP sent via SMS."
            logger.error("Twilio SMS failed (%s): %s", resp.status_code, resp.text)
            return False, "Failed to send SMS. Please try again shortly."
        except Exception as exc:
            logger.exception("Twilio SMS exception: %s", exc)
            return False, "SMS service temporarily unavailable."


class MSG91SMSProvider(BaseSMSProvider):
    """MSG91 v5 OTP API provider (popular in India)."""

    def __init__(self, auth_key: str, template_id: str):
        self.auth_key = auth_key
        self.template_id = template_id

    def send_otp(self, phone_number: str, otp: str, purpose: str = 'login') -> tuple[bool, str]:
        mobile = phone_number.lstrip('+')
        url = "https://control.msg91.com/api/v5/otp"
        headers = {
            "authkey": self.auth_key,
            "Content-Type": "application/json",
        }
        payload = {
            "template_id": self.template_id,
            "mobile": mobile,
            "otp": otp,
            "otp_expiry": 5,
        }
        try:
            resp = requests.post(url, json=payload, headers=headers, timeout=10)
            if 200 <= resp.status_code < 300:
                return True, "OTP sent via SMS."
            logger.error("MSG91 SMS failed (%s): %s", resp.status_code, resp.text)
            return False, "Failed to send SMS. Please try again shortly."
        except Exception as exc:
            logger.exception("MSG91 SMS exception: %s", exc)
            return False, "SMS service temporarily unavailable."


def get_sms_provider() -> BaseSMSProvider:
    provider_name = getattr(settings, 'SMS_PROVIDER', 'console')
    if provider_name == 'twilio':
        sid = getattr(settings, 'TWILIO_ACCOUNT_SID', '')
        token = getattr(settings, 'TWILIO_AUTH_TOKEN', '')
        from_num = getattr(settings, 'TWILIO_FROM_NUMBER', '')
        if sid and token and from_num:
            return TwilioSMSProvider(sid, token, from_num)
        logger.warning("Twilio selected but credentials missing; falling back to ConsoleSMSProvider.")
    elif provider_name == 'msg91':
        key = getattr(settings, 'MSG91_AUTH_KEY', '')
        tpl = getattr(settings, 'MSG91_TEMPLATE_ID', '')
        if key and tpl:
            return MSG91SMSProvider(key, tpl)
        logger.warning("MSG91 selected but credentials missing; falling back to ConsoleSMSProvider.")
    return ConsoleSMSProvider()
