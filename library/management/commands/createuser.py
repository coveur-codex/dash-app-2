from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.management import BaseCommand, CommandError
from django.core.exceptions import ValidationError

from getpass import getpass


class Command(BaseCommand):
    help = "Legt ein reguläres Konto mit interaktiver Passworteingabe an."

    def add_arguments(self, parser):
        parser.add_argument("username")

    def handle(self, *args, **options):
        model = get_user_model()
        if model.objects.filter(username=options["username"]).exists():
            raise CommandError("Dieses Konto existiert bereits.")
        user = model(username=options["username"])
        password = getpass("Passwort: ")
        if password != getpass("Passwort wiederholen: "):
            raise CommandError("Die Passwörter stimmen nicht überein.")
        try:
            validate_password(password, user)
        except ValidationError as exc:
            raise CommandError(" ".join(exc.messages)) from exc
        user.set_password(password)
        user.save()
