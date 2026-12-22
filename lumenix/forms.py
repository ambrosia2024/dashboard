# lumenix/forms.py

from allauth.account.forms import LoginForm, SignupForm
from django import forms
from django.conf import settings
from django.contrib.admin.forms import AdminAuthenticationForm
from django.contrib.auth import get_user_model

from lumenix.security import (
    get_client_ip,
    get_or_create_challenge,
    is_locked,
    record_failure,
    record_success,
    register_attempt,
    should_require_challenge,
    validate_challenge,
    verify_recaptcha,
)

User = get_user_model()


class ProfileCompletionForm(forms.ModelForm):
    """
    Simple form for forcing users to fill in first and last name.
    """
    class Meta:
        model = User
        fields = ["first_name", "last_name"]
        widgets = {
            "first_name": forms.TextInput(attrs={"placeholder": "First name"}),
            "last_name": forms.TextInput(attrs={"placeholder": "Last name"}),
        }


class SecureLoginForm(LoginForm):
    """
    Hardened allauth login form:
    - Honeypot trap for basic bots.
    - Adaptive challenge after suspicious/failed attempts.
    - Cache-backed lockouts for brute-force bursts.
    """

    honey_field = forms.CharField(
        required=False,
        widget=forms.TextInput(
            attrs={
                "autocomplete": "off",
                "tabindex": "-1",
                "aria-hidden": "true",
                "style": "position:absolute;left:-9999px;top:auto;width:1px;height:1px;overflow:hidden;",
            }
        ),
        label="Leave this field empty",
    )

    challenge_answer = forms.CharField(
        required=False,
        label="Security check",
        widget=forms.TextInput(attrs={"autocomplete": "off", "inputmode": "numeric"}),
    )
    recaptcha_token = forms.CharField(required=False, widget=forms.HiddenInput())

    error_messages = {
        "blocked": "Too many sign-in attempts. Please wait and try again.",
        "challenge": "Security verification failed. Please try again.",
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.fields["login"].widget.attrs.update(
            {"placeholder": "name@example.com", "autocomplete": "email", "autofocus": "autofocus"}
        )
        self.fields["password"].widget.attrs.update(
            {"placeholder": "Enter your password", "autocomplete": "current-password"}
        )

        login_value = ""
        if hasattr(self, "data"):
            login_value = (self.data.get("login") or "").strip().lower()

        self.challenge_required = should_require_challenge(self.request, login_value)
        if self.challenge_required:
            rotate_on_get = getattr(self.request, "method", "GET").upper() == "GET"
            question, _ = get_or_create_challenge(self.request, rotate=rotate_on_get)
            self.fields["challenge_answer"].required = True
            self.fields["challenge_answer"].label = f"Security check: {question} = ?"
        else:
            self.fields["challenge_answer"].widget = forms.HiddenInput()

        # Keep this hidden for humans, visible for simplistic bots.
        self.fields["honey_field"].help_text = ""

        recaptcha_site_key = (getattr(settings, "RECAPTCHA_SITE_KEY", "") or "").strip()
        self.recaptcha_enabled = bool(getattr(settings, "RECAPTCHA_ENABLED", False) and recaptcha_site_key)
        self.fields["recaptcha_token"].widget.attrs["data-site-key"] = recaptcha_site_key

    def clean(self):
        login_value = (self.data.get("login") or "").strip().lower()

        # Burst counter on each POST, even before credential validation.
        attempts = register_attempt(self.request)
        if attempts > getattr(settings, "LOGIN_BURST_LIMIT_PER_MINUTE", 20) or is_locked(self.request, login_value):
            raise forms.ValidationError(self.error_messages["blocked"])

        # Every bot check runs BEFORE the password is tried. Checked after it,
        # the error message tells a guesser whether the password was right
        # ("invalid credentials" versus "security verification failed") without
        # the challenge ever being solved, so it would slow only real users.
        if (self.data.get("honey_field") or "").strip():
            record_failure(self.request, login_value)
            raise forms.ValidationError(self.error_messages["challenge"])

        if self.challenge_required:
            answer = self.data.get("challenge_answer")
            if not validate_challenge(self.request, answer):
                record_failure(self.request, login_value)
                raise forms.ValidationError(self.error_messages["challenge"])

        if self.recaptcha_enabled:
            token = (self.data.get("recaptcha_token") or "").strip()
            if not verify_recaptcha(token, get_client_ip(self.request)):
                record_failure(self.request, login_value)
                raise forms.ValidationError("CAPTCHA verification failed. Please try again.")

        try:
            cleaned_data = super().clean()
        except forms.ValidationError:
            record_failure(self.request, login_value)
            raise

        record_success(self.request, cleaned_data.get("login") or login_value)
        self.request.session.pop("login_challenge", None)
        return cleaned_data


class NamedSignupForm(SignupForm):
    """
    Allauth signup form that also collects first and last name, so a new
    account never lands in the profile-completion gate after signing up.
    The allauth adapter copies both names onto the user in ``save_user``.
    """

    first_name = forms.CharField(
        label="First name",
        max_length=150,
        widget=forms.TextInput(attrs={"placeholder": "First name", "autocomplete": "given-name"}),
    )
    last_name = forms.CharField(
        label="Last name",
        max_length=150,
        widget=forms.TextInput(attrs={"placeholder": "Last name", "autocomplete": "family-name"}),
    )

    field_order = ["first_name", "last_name", "email", "password1", "password2"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["email"].widget.attrs.update({"placeholder": "name@example.com", "autocomplete": "email"})
        self.fields["password1"].widget.attrs.update(
            {"placeholder": "Create a password", "autocomplete": "new-password"}
        )
        if "password2" in self.fields:
            self.fields["password2"].widget.attrs.update(
                {"placeholder": "Repeat your password", "autocomplete": "new-password"}
            )

    def clean_first_name(self):
        return self.cleaned_data["first_name"].strip()

    def clean_last_name(self):
        return self.cleaned_data["last_name"].strip()


class EmailOrUsernameAdminAuthenticationForm(AdminAuthenticationForm):
    """
    Admin login form that accepts either username or email in the identifier field.
    """

    error_messages = {
        **AdminAuthenticationForm.error_messages,
        "invalid_login": "Please enter a valid email or username and password for a staff account. Both fields may be case-sensitive.",
    }

    def __init__(self, request=None, *args, **kwargs):
        super().__init__(request, *args, **kwargs)
        self.fields["username"].label = "Email or username"
        self.fields["username"].widget.attrs["autofocus"] = True
