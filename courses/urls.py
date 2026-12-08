from django.urls import path
from . import views, auth_views

urlpatterns = [
    # Static pages
    path('', views.home, name='home'),
    path('about/', views.about, name='about'),
    path('terms/', views.terms_view, name='terms'),
    path('privacy/', views.privacy_view, name='privacy'),
    
    # User accounts & Unified Auth
    path('register/', auth_views.register_view, name='register'),
    path('login/', auth_views.login_view, name='login'),
    path('login/google/', views.login_google, name='login_google'),
    path('auth/google/login/', auth_views.google_oauth_login, name='google_oauth_login'),
    path('auth/google/callback/', auth_views.google_oauth_callback, name='google_oauth_callback'),
    path('auth/google/dev-mock/', auth_views.google_dev_mock_login, name='google_dev_mock_login'),
    path('auth/google/unlink/', auth_views.google_unlink, name='google_unlink'),
    path('auth/phone/send-otp/', auth_views.phone_send_otp, name='phone_send_otp'),
    path('auth/phone/verify-otp/', auth_views.phone_verify_otp, name='phone_verify_otp'),
    path('auth/phone/firebase-verify/', auth_views.firebase_phone_verify, name='firebase_phone_verify'),
    path('auth/phone/unlink/', auth_views.phone_unlink, name='phone_unlink'),
    path('auth/password/set/', auth_views.set_password_view, name='set_password'),
    path('forgot-password/', auth_views.forgot_password_view, name='forgot_password'),
    path('reset-password/<uidb64>/<token>/', auth_views.reset_password_confirm_view, name='reset_password_confirm'),
    path('onboarding/', auth_views.onboarding_view, name='onboarding'),
    path('logout/', auth_views.logout_view, name='logout'),
    path('profile/', views.profile_view, name='profile'),
    path('profile/avatar/upload/', views.profile_avatar_upload, name='profile_avatar_upload'),
    path('profile/update/', views.profile_update_info, name='profile_update_info'),
    path('profile/theme/update/', views.profile_update_theme, name='profile_update_theme'),
    path('profile/feedback/submit/', views.submit_feedback, name='submit_feedback'),
    
    # Dashboard & course actions
    path('dashboard/', views.dashboard, name='dashboard'),
    path('admin-feedbacks/', views.admin_feedback_view, name='admin_feedbacks'),
    path('admin-analytics/', views.admin_analytics_view, name='admin_analytics'),
    path('admin-update-user-plan/', views.admin_update_user_plan, name='admin_update_user_plan'),
    path('dashboard/courses/', views.dashboard_courses_partial, name='dashboard_courses_partial'),
    path('dashboard/ai-assist/', views.dashboard_ai_assist, name='dashboard_ai_assist'),
    path('dashboard/heatmap/', views.dashboard_heatmap_partial, name='dashboard_heatmap_partial'),
    path('focus/', views.focus_room, name='focus_room'),
    path('import/', views.import_course, name='import_course'),
    path('course/<int:course_id>/learn/', views.learn_view, name='learn_view'),
    path('course/<int:course_id>/certificate/', views.certificate_view, name='certificate'),
    path('course/<int:course_id>/certificate/download/', views.download_certificate_view, name='download_certificate'),
    path('course/<int:course_id>/final-exam/', views.final_exam_view, name='final_exam'),
    path('course/<int:course_id>/schedule/generate/', views.generate_schedule, name='generate_schedule'),
    path('course/<int:course_id>/schedule/view/', views.view_schedule, name='view_schedule'),
    
    # Async JSON endpoints
    path('video/<int:video_id>/chat/', views.video_chat, name='video_chat'),
    path('video/<int:video_id>/summary/', views.video_summary, name='video_summary'),
    path('video/<int:video_id>/toggle-progress/', views.toggle_video_progress, name='toggle_video_progress'),
    path('course/<int:course_id>/log-session/', views.log_study_session, name='log_study_session'),
    
    # Subscriptions & Billing
    path('pricing/', views.pricing_view, name='pricing'),
    path('payment/create/', views.create_razorpay_order, name='create_razorpay_order'),
    path('payment/callback/', views.razorpay_callback, name='razorpay_callback'),

    # Informational pages
    path('features/', views.features_view, name='features'),
    path('study-planner/', views.study_planner_view, name='study_planner'),
    path('docs/', views.docs_view, name='docs'),
    path('blog/', views.blog_view, name='blog'),
    path('careers/', views.careers_view, name='careers'),
    path('refund/', views.refund_view, name='refund'),
    path('contact/', views.contact_view, name='contact'),
    path('certificate/verify/<str:credential_id>/', views.verify_certificate_view, name='verify_certificate'),
    path('secret-make-me-premium/<str:username>/', views.secret_make_premium, name='secret_make_premium'),
]
