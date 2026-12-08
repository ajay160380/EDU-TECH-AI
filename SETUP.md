# EduTech AI — Setup & Production Checklist

## 1. Local Development Setup

```bash
# 1. Activate virtualenv & install dependencies
source venv/bin/activate
pip install -r requirements.txt

# 2. Configure environment variables
cp .env.example .env

# 3. Apply database migrations
python manage.py migrate

# 4. Run the development server
python manage.py runserver
```

In local development (`DJANGO_DEBUG=True`):
- **Email**: Password reset emails (HTML + text) print directly to the terminal console (`ConsoleEmailBackend`).
- **SMS OTP**: 6-digit OTPs print directly to the terminal console (`ConsoleSMSProvider`).
- **Google Sign-In**: If `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` are unset, clicking **Continue with Google** opens a `[Dev Mock OAuth]` account chooser for testing new and existing account linking.

---

## 2. Google Cloud Console Setup (OAuth 2.0)

1. Go to [Google Cloud Console](https://console.cloud.google.com/) -> **APIs & Services** -> **OAuth consent screen**.
   - Choose **External**, fill in App name (`EduTech AI`), User support email, and Developer contact email.
   - Add scopes: `openid`, `email`, `profile`.
2. Go to **Credentials** -> **Create Credentials** -> **OAuth client ID** -> **Web application**.
3. Add **Authorized JavaScript origins**:
   - Localhost: `http://127.0.0.1:8000` and `http://localhost:8000`
   - Production: `https://your-production-domain.com`
4. Add **Authorized redirect URIs**:
   - Localhost: `http://127.0.0.1:8000/auth/google/callback/` and `http://localhost:8000/auth/google/callback/`
   - Production: `https://your-production-domain.com/auth/google/callback/`
5. Copy the **Client ID** and **Client Secret** into `.env`:
   ```env
   GOOGLE_CLIENT_ID=your-client-id.apps.googleusercontent.com
   GOOGLE_CLIENT_SECRET=your-client-secret
   ```

---

## 3. SMS Provider Setup (India +91 OTP)

Set `SMS_PROVIDER` in `.env` to `console` (dev), `msg91` (recommended for India), or `twilio`.

### Option A: MSG91 (Recommended for India)
1. Create an account at [msg91.com](https://msg91.com/) and register your DLT Sender ID & OTP template.
2. Set in `.env`:
   ```env
   SMS_PROVIDER=msg91
   MSG91_AUTH_KEY=your-auth-key
   MSG91_TEMPLATE_ID=your-dlt-template-id
   ```

### Option B: Twilio
1. Create a Twilio account at [twilio.com](https://www.twilio.com/) and get a phone number.
2. Set in `.env`:
   ```env
   SMS_PROVIDER=twilio
   TWILIO_ACCOUNT_SID=ACxxxxxxxxxxxxxxxxxxxx
   TWILIO_AUTH_TOKEN=xxxxxxxxxxxxxxxxxxxxxx
   TWILIO_FROM_NUMBER=+1XXXXXXXXXX
   ```

---

## 4. Email (SMTP) Setup

For production password reset emails (HTML + plain text):
```env
EMAIL_HOST=smtp.gmail.com   # or smtp.resend.com / smtp.sendgrid.net
EMAIL_PORT=587
EMAIL_HOST_USER=your-smtp-user
EMAIL_HOST_PASSWORD=your-app-password
EMAIL_USE_TLS=True
DEFAULT_FROM_EMAIL=EduTech AI <noreply@edutech.ai>
```

---

## 5. Production Deployment Checklist

- Set `DJANGO_DEBUG=False`
- Set a strong random `DJANGO_SECRET_KEY`
- Set `DJANGO_ALLOWED_HOSTS=yourdomain.com` and `DJANGO_CSRF_TRUSTED_ORIGINS=https://yourdomain.com`
- Ensure HTTPS is enabled (required for `SESSION_COOKIE_SECURE`, `CSRF_COOKIE_SECURE`, Google OAuth, and PWA Service Worker)
- Run `python manage.py collectstatic --noinput` and `python manage.py migrate`

---

## 6. Test Checklist

Run automated tests:
```bash
python manage.py test courses
```

Manual verification checklist:
- [ ] **Email Signup**: Create account, verify password strength meter, terms checkbox, redirect to `/onboarding/`, save Class/Target/Language -> `/dashboard/`.
- [ ] **Email Login**: Sign in with email OR username, test "Remember me", test `?next=/profile/` redirect.
- [ ] **Wrong Password & Lockout**: Enter wrong password 5 times -> verify 15-minute lockout message.
- [ ] **Google Login (New + Existing)**: Sign in with new Google email -> auto-creates account & redirects to onboarding; sign in with email matching existing user -> links to same account without duplicate user. Test cancel (`?error=access_denied`) -> friendly message.
- [ ] **Forgot / Reset Password**: Request reset on `/forgot-password/` -> generic message (no user enumeration) -> open link from console/email -> set new password -> sign in. Also test Mobile OTP reset tab.
- [ ] **Phone OTP**:
  - [ ] Success: `+91` 10-digit number -> Send OTP -> enter 6-digit OTP from console -> logged in.
  - [ ] Wrong OTP: decrements remaining attempts, locks after 5 wrong tries.
  - [ ] Expired OTP: rejected after 5 minutes.
  - [ ] Resend: 30s cooldown enforced both in UI and server (`429`).
- [ ] **Profile Link / Unlink**: In `/profile/` -> Sign-In & Security -> link/change phone via OTP, set/change password, link/unlink Google. Verify last remaining login method cannot be removed.
- [ ] **PWA Install**: Verify `/manifest.json` and `/sw.js` load with 200, "Install App" banner appears on supported browsers (and iOS Safari hint on iOS), offline fallback renders at `/offline/`.
- [ ] **Responsive Checks (no horizontal scroll or clipping)**: Test at `320px`, `375px`, `768px`, `1024px`, `1440px`, and mobile landscape.
