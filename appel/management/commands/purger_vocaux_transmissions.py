from django.core.management.base import BaseCommand, CommandError

from appel.services import purger_vocaux_equipe_expires


class Command(BaseCommand):
    help = "Delete expired group voice files while keeping their chat messages."

    def handle(self, *args, **options):
        supprimes, echecs = purger_vocaux_equipe_expires()
        self.stdout.write(f"Deleted {supprimes} expired transmission voice file(s).")
        if echecs:
            raise CommandError(f"Could not delete {echecs} expired transmission voice file(s).")
