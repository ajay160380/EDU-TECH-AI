import datetime
from unittest.mock import patch

from django.contrib.auth.hashers import make_password
from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import PhoneOTP, UserProfile
from .sms import normalize_indian_phone


class PhoneNormalizationTests(TestCase):
    def test_valid_indian_numbers(self):
        self.assertEqual(normalize_indian_phone('9876543210'), '+919876543210')
        self.assertEqual(normalize_indian_phone('+91 98765-43210'), '+919876543210')
        self.assertEqual(normalize_indian_phone('09876543210'), '+919876543210')
        self.assertEqual(normalize_indian_phone('919876543210'), '+919876543210')

    def test_invalid_numbers(self):
        self.assertIsNone(normalize_indian_phone('1234567890'))  # must start with 6-9
        self.assertIsNone(normalize_indian_phone('98765'))
        self.assertIsNone(normalize_indian_phone('abcdefghij'))


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
class AuthFlowsTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = Client()

    def test_email_signup_onboarding_and_login_logout(self):
        # Signup
        resp = self.client.post(reverse('register'), {
            'full_name': 'Aarav Sharma',
            'email': 'aarav@example.com',
            'password': 'StrongPass@2026',
            'confirm_password': 'StrongPass@2026',
            'agree_terms': 'on',
        })
        self.assertRedirects(resp, reverse('onboarding'), fetch_redirect_response=False)
        user = User.objects.get(email='aarav@example.com')
        self.assertEqual(user.first_name, 'Aarav')

        # Onboarding
        resp = self.client.post(reverse('onboarding'), {
            'student_class': '11',
            'target_exam': 'jee',
            'preferred_language': 'hinglish',
        })
        self.assertRedirects(resp, reverse('dashboard'), fetch_redirect_response=False)
        user.profile.refresh_from_db()
        self.assertTrue(user.profile.onboarding_completed)
        self.assertEqual(user.profile.student_class, '11')

        # Logout
        resp = self.client.get(reverse('logout'))
        self.assertRedirects(resp, reverse('home'), fetch_redirect_response=False)

        # Login with email + remember_me + ?next=/profile/
        resp = self.client.post(reverse('login'), {
            'identifier': 'aarav@example.com',
            'password': 'StrongPass@2026',
            'remember_me': 'on',
            'next': reverse('profile'),
        })
        self.assertRedirects(resp, reverse('profile'), fetch_redirect_response=False)

    def test_wrong_password_and_lockout(self):
        User.objects.create_user(username='testuser', email='test@example.com', password='ValidPass@123')
        for _ in range(5):
            resp = self.client.post(reverse('login'), {
                'identifier': 'test@example.com',
                'password': 'WrongPassword',
            })
            self.assertEqual(resp.status_code, 200)
        # 6th attempt should be locked out even with correct password
        resp = self.client.post(reverse('login'), {
            'identifier': 'test@example.com',
            'password': 'ValidPass@123',
        })
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Too many failed login attempts')

    def test_forgot_and_reset_password_via_email(self):
        user = User.objects.create_user(username='resetuser', email='reset@example.com', password='OldPass@123')
        resp = self.client.post(reverse('forgot_password'), {'email': 'reset@example.com'})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(mail.outbox), 1)
        # Non-existent email returns identical 200 without revealing existence
        resp2 = self.client.post(reverse('forgot_password'), {'email': 'nobody@example.com'})
        self.assertEqual(resp2.status_code, 200)
        self.assertEqual(len(mail.outbox), 1)

        # Extract reset link from email
        body = mail.outbox[0].body
        reset_path = [line.strip() for line in body.splitlines() if '/reset-password/' in line][0]
        from urllib.parse import urlparse
        path = urlparse(reset_path).path

        resp = self.client.post(path, {
            'new_password': 'NewStrongPass@2026',
            'confirm_password': 'NewStrongPass@2026',
        })
        self.assertRedirects(resp, reverse('login'), fetch_redirect_response=False)
        user.refresh_from_db()
        self.assertTrue(user.check_password('NewStrongPass@2026'))

    def test_phone_otp_signup_cooldown_wrong_and_expired(self):
        # Send OTP
        resp = self.client.post(reverse('phone_send_otp'), {
            'phone_number': '9876543210',
            'purpose': 'login',
        })
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(PhoneOTP.objects.filter(phone_number='+919876543210').count(), 1)

        # Immediate resend hits 30s cooldown
        resp_cd = self.client.post(reverse('phone_send_otp'), {
            'phone_number': '9876543210',
            'purpose': 'login',
        })
        self.assertEqual(resp_cd.status_code, 429)

        # Wrong OTP
        resp_bad = self.client.post(reverse('phone_verify_otp'), {
            'phone_number': '9876543210',
            'otp': '000000',
            'purpose': 'login',
        })
        self.assertEqual(resp_bad.status_code, 400)

        # Expired OTP
        otp_obj = PhoneOTP.objects.first()
        otp_obj.expires_at = timezone.now() - datetime.timedelta(minutes=1)
        otp_obj.save()
        resp_exp = self.client.post(reverse('phone_verify_otp'), {
            'phone_number': '9876543210',
            'otp': '123456',
            'purpose': 'login',
        })
        self.assertEqual(resp_exp.status_code, 400)
        self.assertIn('expired', resp_exp.json()['message'].lower())

        # Valid OTP creates unified user & logs in
        PhoneOTP.objects.create(
            phone_number='+919876543210',
            otp_hash=make_password('654321'),
            purpose='login',
            expires_at=timezone.now() + datetime.timedelta(minutes=5),
        )
        resp_ok = self.client.post(reverse('phone_verify_otp'), {
            'phone_number': '9876543210',
            'otp': '654321',
            'purpose': 'login',
        })
        self.assertEqual(resp_ok.status_code, 200)
        self.assertTrue(UserProfile.objects.filter(phone_number='+919876543210', phone_verified=True).exists())

    @override_settings(GOOGLE_CLIENT_ID='cid', GOOGLE_CLIENT_SECRET='csecret')
    @patch('courses.auth_views.requests.get')
    @patch('courses.auth_views.requests.post')
    def test_google_oauth_new_existing_cancel_and_unlink(self, mock_post, mock_get):
        # 1. Cancel state
        session = self.client.session
        session['google_oauth_state'] = 's1'
        session.save()
        resp = self.client.get(reverse('google_oauth_callback') + '?error=access_denied&state=s1')
        self.assertRedirects(resp, reverse('login'), fetch_redirect_response=False)

        # 2. Existing email -> links to same user (no duplicate)
        existing = User.objects.create_user(username='priya', email='priya@gmail.com', password='ValidPass@123')
        session = self.client.session
        session['google_oauth_state'] = 's2'
        session['google_oauth_action'] = 'login'
        session.save()
        mock_post.return_value.json.return_value = {'access_token': 'tok123'}
        mock_get.return_value.json.return_value = {
            'sub': 'google-sub-priya',
            'email': 'priya@gmail.com',
            'name': 'Priya Verma',
        }
        self.client.get(reverse('google_oauth_callback') + '?code=abc&state=s2')
        self.assertEqual(User.objects.filter(email='priya@gmail.com').count(), 1)
        existing.profile.refresh_from_db()
        self.assertEqual(existing.profile.google_uid, 'google-sub-priya')

        # Unlink succeeds because user also has password
        resp_unlink = self.client.post(reverse('google_unlink'))
        self.assertEqual(resp_unlink.status_code, 200)

        # 3. New Google-only user cannot unlink their sole login method
        self.client.logout()
        session = self.client.session
        session['google_oauth_state'] = 's3'
        session['google_oauth_action'] = 'login'
        session.save()
        mock_get.return_value.json.return_value = {
            'sub': 'google-sub-new',
            'email': 'newstudent@gmail.com',
            'name': 'New Student',
        }
        self.client.get(reverse('google_oauth_callback') + '?code=xyz&state=s3')
        resp_blocked = self.client.post(reverse('google_unlink'))
        self.assertEqual(resp_blocked.status_code, 400)

    @patch('courses.utils.verify_firebase_token')
    def test_firebase_phone_verify(self, mock_verify):
        mock_verify.return_value = {'uid': 'fb_uid_1', 'phone_number': '+919811223344', 'email': '', 'name': ''}
        resp = self.client.post(reverse('firebase_phone_verify'), {'id_token': 'fake_fb_token', 'purpose': 'login'})
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(UserProfile.objects.filter(phone_number='+919811223344', phone_verified=True).exists())

    def test_pwa_and_seo_endpoints(self):
        for name, ctype in [
            ('pwa_manifest', 'application/manifest+json'),
            ('pwa_sw', 'application/javascript'),
            ('offline', 'text/html'),
            ('robots_txt', 'text/plain'),
            ('sitemap_xml', 'application/xml'),
        ]:
            resp = self.client.get(reverse(name))
            self.assertEqual(resp.status_code, 200)
            self.assertIn(ctype, resp['Content-Type'])
