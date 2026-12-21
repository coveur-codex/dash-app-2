from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import UserCreationForm
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods

from .models import Collection, Membership
from .provision import provision_library
from .scope import database_scope, user_scope


class LibraryForm(forms.Form):
    tenant = forms.SlugField(label="Mandantenkürzel", max_length=50)
    tenant_name = forms.CharField(label="Name des Mandanten", max_length=150)
    collection = forms.CharField(label="Name des Videobestands", max_length=150)
    folder = forms.CharField(label="Ordner unter VIDEO_DIR", max_length=1000)
    user = forms.CharField(label="Benutzername", max_length=150)
    editor = forms.BooleanField(label="Importe und Analysen erlauben", initial=True, required=False)

    def clean_user(self):
        try:
            return get_user_model().objects.get(username=self.cleaned_data["user"])
        except get_user_model().DoesNotExist as exc:
            raise ValidationError("Dieses Konto zuerst anlegen.") from exc


@login_required
@require_http_methods(["GET", "POST"])
def setup(request):
    if not request.user.is_superuser:
        raise Http404

    action = request.POST.get("action") if request.method == "POST" else None
    account_form = UserCreationForm(request.POST if action == "account" else None, prefix="account")
    library_form = LibraryForm(
        request.POST if action == "library" else None, prefix="library",
        initial={"user": request.user.username},
    )
    with user_scope(request.user.pk), database_scope("dash2.setup", "on"):
        if action == "account" and account_form.is_valid():
            try:
                with transaction.atomic():
                    account_form.save()
            except IntegrityError:
                account_form.add_error("username", "Diese Person hat bereits ein Konto.")
            else:
                return redirect("setup")
        if action == "library" and library_form.is_valid():
            values = library_form.cleaned_data
            try:
                provision_library(
                    values["user"], values["tenant"], values["tenant_name"], values["collection"],
                    values["folder"], editor=values["editor"],
                )
            except (ValueError, ValidationError) as exc:
                library_form.add_error("folder", str(exc))
            else:
                return redirect("setup")
        return render(request, "library/setup.html", {
            "account_form": account_form, "library_form": library_form, "tab": "setup",
            "collections": Collection.objects.select_related("tenant").order_by("tenant__slug", "name"),
            "memberships": Membership.objects.select_related("tenant", "user").order_by("tenant__slug", "user__username"),
            "accounts": get_user_model().objects.order_by("username").values_list("username", flat=True),
        })
