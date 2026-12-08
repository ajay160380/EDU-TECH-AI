import datetime
import logging
import secrets
from urllib.parse import urlencode

import requests
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, login, logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.models import User
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.tokens import default_token_generator
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.mail import EmailMultiAlternatives
from django.core.validators import validate_email
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes, force_str
from django.utils.http import url_has_allowed_host_and_scheme, urlsafe_base64_decode, urlsafe_base64_encode
from django.views.decorators.http import require_POST

from .models import PhoneOTP, UserProfile
from .sms import get_sms_provider, normalize_indian_phone

logger = logging.getLogger(__name__)

LOGIN_MAX_ATTEMPTS = 5
LOGIN_LOCKOUT_SECONDS = 900  # 15 minutes
OTP_EXPIRY_MINUTES = 5
OTP_COOLDOWN_SECONDS = 30
OTP_MAX_ATTEMPTS = 5
OTP_SEND_MAX_PER_WINDOW = 5
OTP_SEND_WINDOW_SECONDS = 900  # 15 minutes


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _get_client_ip(request) -> str:
    xff = request.META.get('HTTP_X_FORWARDED_FOR', '')
    if xff:
        return xff.split(',')[0].strip()
    return request.META.get('REMOTE_ADDR', 'unknown')


def _get_safe_next_url(request, default_name='dashboard') -> str:
    next_url = request.POST.get('next') or request.GET.get('next') or ''
    if next_url and url_has_allowed_host_and_scheme(
        url=next_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return next_url
    return reverse(default_name)


def _post_auth_redirect_url(request, user, next_url: str | None = None) -> str:
    profile, _ = UserProfile.objects.get_or_create(user=user)
    target = next_url or _get_safe_next_url(request, 'dashboard')
    if not profile.onboarding_completed:
        onboarding_url = reverse('onboarding')
        if target and target != reverse('dashboard'):
            return f"{onboarding_url}?{urlencode({'next': target})}"
        return onboarding_url
    return target


def _generate_unique_username(base: str) -> str:
    clean = ''.join(c for c in base.lower() if c.isalnum() or c == '_')[:20] or 'student'
    candidate = clean
    counter = 1
    while User.objects.filter(username=candidate).exists():
        candidate = f"{clean}_{counter}"
        counter += 1
    return candidate


def _auth_context(request, mode='login', tab='email', errors=None, form_data=None):
    next_url = request.POST.get('next') or request.GET.get('next') or ''
    google_configured = bool(
        getattr(settings, 'GOOGLE_CLIENT_ID', '') and getattr(settings, 'GOOGLE_CLIENT_SECRET', '')
    )
    firebase_configured = bool(
        getattr(settings, 'FIREBASE_API_KEY', '') and getattr(settings, 'FIREBASE_AUTH_DOMAIN', '')
    )
    return {
        'mode': mode,
        'active_tab': tab,
        'next_url': next_url,
        'errors': errors or {},
        'form_data': form_data or {},
        'google_oauth_configured': google_configured,
        'sms_provider': getattr(settings, 'SMS_PROVIDER', 'console'),
        'firebase_configured': firebase_configured,
        'firebase_api_key': getattr(settings, 'FIREBASE_API_KEY', ''),
        'firebase_auth_domain': getattr(settings, 'FIREBASE_AUTH_DOMAIN', ''),
        'firebase_project_id': getattr(settings, 'FIREBASE_PROJECT_ID', ''),
        'firebase_app_id': getattr(settings, 'FIREBASE_APP_ID', ''),
        'debug_mode': settings.DEBUG,
    }


def _login_or_create_google_user(request, sub: str, email: str, name: str = '') -> User:
    # 1. Existing user with this Google UID
    profile = UserProfile.objects.filter(google_uid=sub).select_related('user').first()
    if profile:
        return profile.user

    # 2. Existing user with same verified email -> link (no duplicate accounts)
    if email:
        existing_user = User.objects.filter(email__iexact=email).first()
        if existing_user:
            prof, _ = UserProfile.objects.get_or_create(user=existing_user)
            prof.google_uid = sub
            prof.google_email = email
            prof.save()
            return existing_user

    # 3. Create new user
    base_name = email.split('@')[0] if email else f"google_{sub[:10]}"
    username = _generate_unique_username(base_name)
    user = User.objects.create_user(username=username, email=email or '')
    user.set_unusable_password()
    if name:
        parts = name.strip().split(None, 1)
        user.first_name = parts[0][:150]
        if len(parts) > 1:
            user.last_name = parts[1][:150]
    user.save()

    prof, _ = UserProfile.objects.get_or_create(user=user)
    prof.google_uid = sub
    prof.google_email = email or ''
    prof.save()
    user.refresh_from_db()
    return user


# ---------------------------------------------------------------------------
# Email + Password Auth Views
# ---------------------------------------------------------------------------

def login_view(request):
    if request.user.is_authenticated:
        return redirect(_post_auth_redirect_url(request, request.user))

    tab = request.GET.get('tab', 'email')
    if tab not in ('email', 'phone'):
        tab = 'email'

    errors = {}
    form_data = {}

    if request.method == 'POST':
        identifier = request.POST.get('identifier', '').strip()
        password = request.POST.get('password', '')
        remember_me = request.POST.get('remember_me') == 'on'
        form_data = {'identifier': identifier, 'remember_me': remember_me}

        ip = _get_client_ip(request)
        rate_key = f"login_fail:{ip}:{identifier.lower()}"
        fail_count = cache.get(rate_key, 0)

        if fail_count >= LOGIN_MAX_ATTEMPTS:
            errors['general'] = (
                "Too many failed login attempts. Please wait 15 minutes or reset your password."
            )
            return render(request, 'courses/auth.html', _auth_context(request, 'login', 'email', errors, form_data))

        if not identifier:
            errors['identifier'] = "Please enter your email address or username."
        if not password:
            errors['password'] = "Please enter your password."

        if not errors:
            # Allow login by email (case-insensitive) OR username
            user_obj = User.objects.filter(email__iexact=identifier).first()
            auth_username = user_obj.username if user_obj else identifier
            user = authenticate(request, username=auth_username, password=password)

            if user is not None and user.is_active:
                cache.delete(rate_key)
                login(request, user)
                request.session.set_expiry(settings.SESSION_COOKIE_AGE if remember_me else 0)
                messages.success(request, f"Welcome back, {user.first_name or user.username}!")
                return redirect(_post_auth_redirect_url(request, user))
            else:
                cache.set(rate_key, fail_count + 1, LOGIN_LOCKOUT_SECONDS)
                remaining = max(0, LOGIN_MAX_ATTEMPTS - (fail_count + 1))
                if remaining == 0:
                    errors['general'] = "Account temporarily locked for 15 minutes due to repeated failed attempts."
                else:
                    errors['general'] = f"Invalid email/username or password. ({remaining} attempt{'s' if remaining != 1 else ''} remaining)"

    return render(request, 'courses/auth.html', _auth_context(request, 'login', tab, errors, form_data))


def register_view(request):
    if request.user.is_authenticated:
        return redirect(_post_auth_redirect_url(request, request.user))

    errors = {}
    form_data = {}

    if request.method == 'POST':
        full_name = request.POST.get('full_name', '').strip()
        email = request.POST.get('email', '').strip().lower()
        password = request.POST.get('password', '')
        confirm_password = request.POST.get('confirm_password', '')
        agree_terms = request.POST.get('agree_terms') == 'on'

        form_data = {'full_name': full_name, 'email': email, 'agree_terms': agree_terms}

        if not full_name:
            errors['full_name'] = "Please enter your full name."

        if not email:
            errors['email'] = "Please enter your email address."
        else:
            try:
                validate_email(email)
            except ValidationError:
                errors['email'] = "Please enter a valid email address."
            else:
                if User.objects.filter(email__iexact=email).exists():
                    errors['email'] = "An account with this email already exists. Try signing in instead."

        if not password:
            errors['password'] = "Please choose a password."
        else:
            temp_user = User(username=email.split('@')[0] if '@' in email else 'student', email=email, first_name=full_name)
            try:
                validate_password(password, user=temp_user)
            except ValidationError as exc:
                errors['password'] = " ".join(exc.messages)

        if password != confirm_password:
            errors['confirm_password'] = "Passwords do not match."

        if not agree_terms:
            errors['agree_terms'] = "Please accept the Terms of Service and Privacy Policy."

        if not errors:
            username = _generate_unique_username(email.split('@')[0])
            name_parts = full_name.split(None, 1)
            user = User.objects.create_user(
                username=username,
                email=email,
                password=password,
                first_name=name_parts[0][:150],
                last_name=name_parts[1][:150] if len(name_parts) > 1 else '',
            )
            login(request, user)
            messages.success(request, f"Welcome to EduTech AI, {user.first_name or user.username}!")
            return redirect(_post_auth_redirect_url(request, user))

    return render(request, 'courses/auth.html', _auth_context(request, 'signup', 'email', errors, form_data))


def logout_view(request):
    logout(request)
    messages.success(request, "You have been signed out safely.")
    return redirect('home')


# ---------------------------------------------------------------------------
# Google OAuth 2.0
# ---------------------------------------------------------------------------

def google_oauth_login(request):
    client_id = getattr(settings, 'GOOGLE_CLIENT_ID', '')
    client_secret = getattr(settings, 'GOOGLE_CLIENT_SECRET', '')
    if not client_id or not client_secret:
        messages.error(
            request,
            "Google Sign-In is not configured yet. Please add GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in .env."
        )
        return redirect('login')

    action = request.GET.get('action', 'login')
    if action not in ('login', 'link'):
        action = 'login'
    if action == 'link' and not request.user.is_authenticated:
        return redirect('login')

    state = secrets.token_urlsafe(32)
    request.session['google_oauth_state'] = state
    request.session['google_oauth_action'] = action
    request.session['google_oauth_next'] = request.GET.get('next', '')

    redirect_uri = getattr(settings, 'GOOGLE_REDIRECT_URI', '') or request.build_absolute_uri(
        reverse('google_oauth_callback')
    )
    params = {
        'client_id': client_id,
        'redirect_uri': redirect_uri,
        'response_type': 'code',
        'scope': 'openid email profile',
        'state': state,
        'prompt': 'select_account',
        'access_type': 'online',
    }
    return redirect(f"https://accounts.google.com/o/oauth2/v2/auth?{urlencode(params)}")


def google_oauth_callback(request):
    error = request.GET.get('error')
    action = request.session.pop('google_oauth_action', 'login')
    next_url = request.session.pop('google_oauth_next', '')
    expected_state = request.session.pop('google_oauth_state', None)
    returned_state = request.GET.get('state')

    fallback_redirect = 'profile' if action == 'link' else 'login'

    if error:
        if error == 'access_denied':
            messages.info(request, "Google sign-in was cancelled. You can try again or use email/phone.")
        else:
            messages.error(request, f"Google sign-in failed ({error}). Please try again.")
        return redirect(fallback_redirect)

    if not expected_state or not returned_state or not secrets.compare_digest(expected_state, returned_state):
        messages.error(request, "Security check failed (invalid OAuth state). Please try again.")
        return redirect(fallback_redirect)

    code = request.GET.get('code')
    if not code:
        messages.error(request, "Missing authorization code from Google.")
        return redirect(fallback_redirect)

    redirect_uri = getattr(settings, 'GOOGLE_REDIRECT_URI', '') or request.build_absolute_uri(
        reverse('google_oauth_callback')
    )
    try:
        token_resp = requests.post(
            'https://oauth2.googleapis.com/token',
            data={
                'code': code,
                'client_id': settings.GOOGLE_CLIENT_ID,
                'client_secret': settings.GOOGLE_CLIENT_SECRET,
                'redirect_uri': redirect_uri,
                'grant_type': 'authorization_code',
            },
            timeout=10,
        )
        token_data = token_resp.json()
        access_token = token_data.get('access_token')
        if not access_token:
            logger.error("Google token exchange error: %s", token_data)
            messages.error(request, "Could not complete Google authentication. Please try again.")
            return redirect(fallback_redirect)

        userinfo_resp = requests.get(
            'https://openidconnect.googleapis.com/v1/userinfo',
            headers={'Authorization': f'Bearer {access_token}'},
            timeout=10,
        )
        userinfo = userinfo_resp.json()
        sub = userinfo.get('sub')
        email = (userinfo.get('email') or '').strip().lower()
        name = userinfo.get('name', '')

        if not sub:
            messages.error(request, "Google did not return a valid account identifier.")
            return redirect(fallback_redirect)

        if action == 'link' and request.user.is_authenticated:
            if UserProfile.objects.filter(google_uid=sub).exclude(user=request.user).exists():
                messages.error(request, "This Google account is already linked to another EduTech AI account.")
                return redirect('profile')
            prof, _ = UserProfile.objects.get_or_create(user=request.user)
            prof.google_uid = sub
            prof.google_email = email
            prof.save()
            messages.success(request, f"Google account ({email or 'verified'}) linked successfully!")
            return redirect('profile')

        user = _login_or_create_google_user(request, sub, email, name)
        login(request, user)
        messages.success(request, f"Signed in with Google as {user.first_name or user.username}!")
        safe_next = next_url if (
            next_url and url_has_allowed_host_and_scheme(next_url, {request.get_host()}, request.is_secure())
        ) else None
        return redirect(_post_auth_redirect_url(request, user, safe_next))

    except Exception as exc:
        logger.exception("Google OAuth callback failed: %s", exc)
        messages.error(request, "Network error while contacting Google. Please try again.")
        return redirect(fallback_redirect)


@require_POST
def google_dev_mock_login(request):
    """
    Development-only mock Google sign-in when GOOGLE_CLIENT_ID is not configured.
    Blocked whenever DEBUG is False.
    """
    if not settings.DEBUG:
        return JsonResponse({'status': 'error', 'message': 'Disabled in production.'}, status=403)

    email = (request.POST.get('email') or '').strip().lower()
    name = (request.POST.get('name') or '').strip()
    if not email:
        return JsonResponse({'status': 'error', 'message': 'Email required.'}, status=400)

    sub = f"dev_google_{email}"
    user = _login_or_create_google_user(request, sub, email, name)
    login(request, user)
    next_url = request.POST.get('next') or ''
    safe_next = next_url if (
        next_url and url_has_allowed_host_and_scheme(next_url, {request.get_host()}, request.is_secure())
    ) else None
    return JsonResponse({
        'status': 'success',
        'username': user.username,
        'redirect_url': _post_auth_redirect_url(request, user, safe_next),
    })


@login_required
@require_POST
def google_unlink(request):
    profile, _ = UserProfile.objects.get_or_create(user=request.user)
    if not profile.google_uid:
        return JsonResponse({'status': 'error', 'message': 'No Google account is linked.'}, status=400)
    if profile.login_methods_count() <= 1:
        return JsonResponse({
            'status': 'error',
            'message': 'Cannot unlink Google because it is your only login method. Set a password or verify a mobile number first.',
        }, status=400)

    profile.google_uid = None
    profile.google_email = None
    profile.save()
    return JsonResponse({'status': 'success', 'message': 'Google account unlinked.'})


# ---------------------------------------------------------------------------
# Mobile OTP Auth & Linking
# ---------------------------------------------------------------------------

@require_POST
def phone_send_otp(request):
    raw_phone = request.POST.get('phone_number', '').strip()
    purpose = request.POST.get('purpose', 'login').strip()
    if purpose not in ('login', 'link', 'reset'):
        return JsonResponse({'status': 'error', 'message': 'Invalid OTP purpose.'}, status=400)

    phone = normalize_indian_phone(raw_phone)
    if not phone:
        return JsonResponse({
            'status': 'error',
            'message': 'Enter a valid 10-digit Indian mobile number (starting with 6–9).',
        }, status=400)

    if purpose == 'link':
        if not request.user.is_authenticated:
            return JsonResponse({'status': 'error', 'message': 'Authentication required.'}, status=401)
        if UserProfile.objects.filter(phone_number=phone).exclude(user=request.user).exists():
            return JsonResponse({
                'status': 'error',
                'message': 'This mobile number is already linked to another account.',
            }, status=400)

    # 30-second resend cooldown
    cooldown_key = f"otp_cooldown:{purpose}:{phone}"
    cooldown_until = cache.get(cooldown_key)
    if cooldown_until:
        remaining = max(1, int(cooldown_until - timezone.now().timestamp()))
        return JsonResponse({
            'status': 'error',
            'message': f'Please wait {remaining}s before requesting another OTP.',
            'retry_after': remaining,
        }, status=429)

    # Rate limit per phone + IP
    ip = _get_client_ip(request)
    rate_key = f"otp_send_rate:{ip}:{phone}"
    send_count = cache.get(rate_key, 0)
    if send_count >= OTP_SEND_MAX_PER_WINDOW:
        return JsonResponse({
            'status': 'error',
            'message': 'Too many OTP requests. Please try again in 15 minutes.',
        }, status=429)

    # Invalidate any prior unused OTPs for this phone+purpose
    PhoneOTP.objects.filter(phone_number=phone, purpose=purpose, is_used=False).update(is_used=True)

    otp_code = f"{secrets.randbelow(1000000):06d}"
    PhoneOTP.objects.create(
        phone_number=phone,
        otp_hash=make_password(otp_code),
        purpose=purpose,
        expires_at=timezone.now() + datetime.timedelta(minutes=OTP_EXPIRY_MINUTES),
    )

    provider = get_sms_provider()
    ok, msg = provider.send_otp(phone, otp_code, purpose=purpose)
    if not ok:
        return JsonResponse({'status': 'error', 'message': msg}, status=502)

    cache.set(cooldown_key, timezone.now().timestamp() + OTP_COOLDOWN_SECONDS, OTP_COOLDOWN_SECONDS)
    cache.set(rate_key, send_count + 1, OTP_SEND_WINDOW_SECONDS)

    return JsonResponse({
        'status': 'success',
        'message': f'6-digit OTP sent to {phone}.',
        'phone_number': phone,
        'cooldown': OTP_COOLDOWN_SECONDS,
    })


@require_POST
def phone_verify_otp(request):
    raw_phone = request.POST.get('phone_number', '').strip()
    otp_code = request.POST.get('otp', '').strip()
    purpose = request.POST.get('purpose', 'login').strip()
    next_url = request.POST.get('next', '').strip()

    phone = normalize_indian_phone(raw_phone)
    if not phone:
        return JsonResponse({'status': 'error', 'message': 'Invalid mobile number.'}, status=400)
    if not otp_code or not otp_code.isdigit() or len(otp_code) != 6:
        return JsonResponse({'status': 'error', 'message': 'Please enter the 6-digit OTP.'}, status=400)

    otp_obj = PhoneOTP.objects.filter(
        phone_number=phone, purpose=purpose, is_used=False
    ).order_by('-created_at').first()

    if not otp_obj:
        return JsonResponse({'status': 'error', 'message': 'No active OTP found. Please request a new one.'}, status=400)

    if timezone.now() > otp_obj.expires_at:
        otp_obj.is_used = True
        otp_obj.save(update_fields=['is_used'])
        return JsonResponse({'status': 'error', 'message': 'OTP has expired. Please request a new one.'}, status=400)

    if otp_obj.attempts >= OTP_MAX_ATTEMPTS:
        otp_obj.is_used = True
        otp_obj.save(update_fields=['is_used'])
        return JsonResponse({'status': 'error', 'message': 'Too many incorrect attempts. Please request a new OTP.'}, status=429)

    if not check_password(otp_code, otp_obj.otp_hash):
        otp_obj.attempts += 1
        otp_obj.save(update_fields=['attempts'])
        left = max(0, OTP_MAX_ATTEMPTS - otp_obj.attempts)
        return JsonResponse({
            'status': 'error',
            'message': f'Incorrect OTP. {left} attempt{"s" if left != 1 else ""} remaining.',
        }, status=400)

    # For password reset, validate new password before consuming OTP
    if purpose == 'reset':
        new_password = request.POST.get('new_password', '')
        confirm_password = request.POST.get('confirm_password', '')
        if not new_password or new_password != confirm_password:
            return JsonResponse({'status': 'error', 'message': 'Passwords do not match.'}, status=400)

        profile = UserProfile.objects.filter(phone_number=phone, phone_verified=True).select_related('user').first()
        if not profile:
            otp_obj.is_used = True
            otp_obj.save(update_fields=['is_used'])
            return JsonResponse({'status': 'error', 'message': 'No account found with this verified mobile number.'}, status=400)

        try:
            validate_password(new_password, user=profile.user)
        except ValidationError as exc:
            return JsonResponse({'status': 'error', 'message': ' '.join(exc.messages)}, status=400)

        otp_obj.is_used = True
        otp_obj.save(update_fields=['is_used'])
        profile.user.set_password(new_password)
        profile.user.save()
        messages.success(request, "Password reset successfully! Please sign in with your new password.")
        return JsonResponse({'status': 'success', 'redirect_url': reverse('login')})

    otp_obj.is_used = True
    otp_obj.save(update_fields=['is_used'])

    if purpose == 'link':
        if not request.user.is_authenticated:
            return JsonResponse({'status': 'error', 'message': 'Authentication required.'}, status=401)
        if UserProfile.objects.filter(phone_number=phone).exclude(user=request.user).exists():
            return JsonResponse({'status': 'error', 'message': 'This mobile number is already linked to another account.'}, status=400)
        prof, _ = UserProfile.objects.get_or_create(user=request.user)
        prof.phone_number = phone
        prof.phone_verified = True
        prof.save()
        return JsonResponse({
            'status': 'success',
            'message': f'Mobile number {phone} verified and linked!',
            'phone_number': phone,
        })

    # purpose == 'login'
    profile = UserProfile.objects.filter(phone_number=phone).select_related('user').first()
    if profile:
        user = profile.user
        if not profile.phone_verified:
            profile.phone_verified = True
            profile.save(update_fields=['phone_verified'])
    else:
        username = _generate_unique_username(f"student_{phone[-4:]}")
        user = User.objects.create_user(username=username, email='')
        user.set_unusable_password()
        user.save()
        prof, _ = UserProfile.objects.get_or_create(user=user)
        prof.phone_number = phone
        prof.phone_verified = True
        prof.save()
        user.refresh_from_db()

    login(request, user)
    messages.success(request, f"Welcome to EduTech AI, {user.first_name or user.username}!")
    safe_next = next_url if (
        next_url and url_has_allowed_host_and_scheme(next_url, {request.get_host()}, request.is_secure())
    ) else None
    return JsonResponse({
        'status': 'success',
        'redirect_url': _post_auth_redirect_url(request, user, safe_next),
    })


@require_POST
def firebase_phone_verify(request):
    """
    Verifies a Firebase Phone Auth ID token (free tier), normalizes the +91 phone number,
    and logs in / creates / links the unified User account.
    """
    from .utils import verify_firebase_token

    id_token = request.POST.get('id_token', '').strip()
    purpose = request.POST.get('purpose', 'login').strip()
    next_url = request.POST.get('next', '').strip()

    if not id_token:
        return JsonResponse({'status': 'error', 'message': 'Missing Firebase ID token.'}, status=400)

    info = verify_firebase_token(id_token)
    if not info:
        return JsonResponse({'status': 'error', 'message': 'Invalid or expired Firebase token.'}, status=401)

    phone = normalize_indian_phone(info.get('phone_number', ''))
    if not phone:
        return JsonResponse({'status': 'error', 'message': 'Only valid +91 Indian mobile numbers are supported.'}, status=400)

    if purpose == 'link':
        if not request.user.is_authenticated:
            return JsonResponse({'status': 'error', 'message': 'Authentication required.'}, status=401)
        if UserProfile.objects.filter(phone_number=phone).exclude(user=request.user).exists():
            return JsonResponse({'status': 'error', 'message': 'This mobile number is already linked to another account.'}, status=400)
        prof, _ = UserProfile.objects.get_or_create(user=request.user)
        prof.phone_number = phone
        prof.phone_verified = True
        prof.save()
        return JsonResponse({'status': 'success', 'message': f'Mobile number {phone} linked!', 'phone_number': phone})

    profile = UserProfile.objects.filter(phone_number=phone).select_related('user').first()
    if profile:
        user = profile.user
        if not profile.phone_verified:
            profile.phone_verified = True
            profile.save(update_fields=['phone_verified'])
    else:
        username = _generate_unique_username(f"student_{phone[-4:]}")
        user = User.objects.create_user(username=username, email='')
        user.set_unusable_password()
        user.save()
        prof, _ = UserProfile.objects.get_or_create(user=user)
        prof.phone_number = phone
        prof.phone_verified = True
        prof.save()
        user.refresh_from_db()

    login(request, user)
    messages.success(request, f"Welcome to EduTech AI, {user.first_name or user.username}!")
    safe_next = next_url if (
        next_url and url_has_allowed_host_and_scheme(next_url, {request.get_host()}, request.is_secure())
    ) else None
    return JsonResponse({
        'status': 'success',
        'redirect_url': _post_auth_redirect_url(request, user, safe_next),
    })


@login_required
@require_POST
def phone_unlink(request):
    profile, _ = UserProfile.objects.get_or_create(user=request.user)
    if not profile.phone_number:
        return JsonResponse({'status': 'error', 'message': 'No mobile number is linked.'}, status=400)
    if profile.login_methods_count() <= 1:
        return JsonResponse({
            'status': 'error',
            'message': 'Cannot remove mobile number because it is your only login method. Add an email & password or link Google first.',
        }, status=400)

    profile.phone_number = None
    profile.phone_verified = False
    profile.save()
    return JsonResponse({'status': 'success', 'message': 'Mobile number unlinked from your account.'})


@login_required
@require_POST
def set_password_view(request):
    user = request.user
    current_password = request.POST.get('current_password', '')
    new_password = request.POST.get('new_password', '')
    confirm_password = request.POST.get('confirm_password', '')

    if user.has_usable_password():
        if not current_password or not user.check_password(current_password):
            return JsonResponse({'status': 'error', 'message': 'Current password is incorrect.'}, status=400)

    if not new_password or new_password != confirm_password:
        return JsonResponse({'status': 'error', 'message': 'New passwords do not match.'}, status=400)

    if not user.email:
        email = request.POST.get('email', '').strip().lower()
        if email:
            try:
                validate_email(email)
            except ValidationError:
                return JsonResponse({'status': 'error', 'message': 'Please enter a valid email address.'}, status=400)
            if User.objects.filter(email__iexact=email).exclude(pk=user.pk).exists():
                return JsonResponse({'status': 'error', 'message': 'This email is already used by another account.'}, status=400)
            user.email = email

    try:
        validate_password(new_password, user=user)
    except ValidationError as exc:
        return JsonResponse({'status': 'error', 'message': ' '.join(exc.messages)}, status=400)

    user.set_password(new_password)
    user.save()
    update_session_auth_hash(request, user)
    return JsonResponse({'status': 'success', 'message': 'Password updated successfully!'})


# ---------------------------------------------------------------------------
# Forgot / Reset Password
# ---------------------------------------------------------------------------

def forgot_password_view(request):
    if request.user.is_authenticated:
        return redirect('dashboard')

    email_sent = False
    error_msg = ''
    email_val = ''

    if request.method == 'POST':
        email_val = request.POST.get('email', '').strip().lower()
        ip = _get_client_ip(request)
        rate_key = f"pwd_reset_req:{ip}"
        req_count = cache.get(rate_key, 0)

        if req_count >= 5:
            error_msg = "Too many reset requests. Please wait 15 minutes and try again."
        else:
            try:
                validate_email(email_val)
            except ValidationError:
                error_msg = "Please enter a valid email address."
            else:
                cache.set(rate_key, req_count + 1, 900)
                user = User.objects.filter(email__iexact=email_val, is_active=True).first()
                if user:
                    uid = urlsafe_base64_encode(force_bytes(user.pk))
                    token = default_token_generator.make_token(user)
                    reset_url = request.build_absolute_uri(
                        reverse('reset_password_confirm', kwargs={'uidb64': uid, 'token': token})
                    )
                    ctx = {
                        'user': user,
                        'reset_url': reset_url,
                        'expiry_hours': 1,
                    }
                    text_body = render_to_string('courses/emails/password_reset_email.txt', ctx)
                    html_body = render_to_string('courses/emails/password_reset_email.html', ctx)
                    msg = EmailMultiAlternatives(
                        subject="Reset your EduTech AI password",
                        body=text_body,
                        from_email=settings.DEFAULT_FROM_EMAIL,
                        to=[user.email],
                    )
                    msg.attach_alternative(html_body, "text/html")
                    try:
                        msg.send(fail_silently=False)
                    except Exception as exc:
                        logger.exception("Failed to send password reset email: %s", exc)
                # Never reveal whether the email exists
                email_sent = True

    return render(request, 'courses/forgot_password.html', {
        'email_sent': email_sent,
        'error_msg': error_msg,
        'email_val': email_val,
    })


def reset_password_confirm_view(request, uidb64, token):
    user = None
    try:
        uid = force_str(urlsafe_base64_decode(uidb64))
        user = User.objects.filter(pk=uid, is_active=True).first()
    except Exception:
        user = None

    validlink = bool(user and default_token_generator.check_token(user, token))
    errors = {}

    if validlink and request.method == 'POST':
        new_password = request.POST.get('new_password', '')
        confirm_password = request.POST.get('confirm_password', '')

        if not new_password:
            errors['new_password'] = "Please enter a new password."
        else:
            try:
                validate_password(new_password, user=user)
            except ValidationError as exc:
                errors['new_password'] = " ".join(exc.messages)

        if new_password != confirm_password:
            errors['confirm_password'] = "Passwords do not match."

        if not errors:
            user.set_password(new_password)
            user.save()
            messages.success(request, "Your password has been reset! You can now sign in.")
            return redirect('login')

    return render(request, 'courses/reset_password.html', {
        'validlink': validlink,
        'errors': errors,
    })


# ---------------------------------------------------------------------------
# Post-Login Onboarding (Class 5-12, JEE/NEET/Board, Hinglish/English/Hindi)
# ---------------------------------------------------------------------------

@login_required
def onboarding_view(request):
    profile, _ = UserProfile.objects.get_or_create(user=request.user)
    next_url = _get_safe_next_url(request, 'dashboard')

    if request.method == 'POST':
        student_class = request.POST.get('student_class', '').strip()
        target_exam = request.POST.get('target_exam', '').strip()
        preferred_language = request.POST.get('preferred_language', '').strip()

        valid_classes = {c[0] for c in UserProfile.CLASS_CHOICES}
        valid_targets = {t[0] for t in UserProfile.TARGET_CHOICES}
        valid_langs = {l[0] for l in UserProfile.LANGUAGE_CHOICES}

        errors = {}
        if student_class not in valid_classes:
            errors['student_class'] = "Please select your class."
        if target_exam not in valid_targets:
            errors['target_exam'] = "Please select your target exam."
        if preferred_language not in valid_langs:
            errors['preferred_language'] = "Please select your preferred language."

        if not errors:
            profile.student_class = student_class
            profile.target_exam = target_exam
            profile.preferred_language = preferred_language
            profile.onboarding_completed = True
            profile.save()
            messages.success(request, "Your study profile is ready! Let's start learning.")
            return redirect(next_url)

        return render(request, 'courses/onboarding.html', {
            'profile': profile,
            'next_url': next_url,
            'errors': errors,
            'class_choices': UserProfile.CLASS_CHOICES,
            'target_choices': UserProfile.TARGET_CHOICES,
            'language_choices': UserProfile.LANGUAGE_CHOICES,
        })

    return render(request, 'courses/onboarding.html', {
        'profile': profile,
        'next_url': next_url,
        'errors': {},
        'class_choices': UserProfile.CLASS_CHOICES,
        'target_choices': UserProfile.TARGET_CHOICES,
        'language_choices': UserProfile.LANGUAGE_CHOICES,
    })
