"""Invalidate `${username}nutenai` passwords left over from the Google sign-in flow.

Background: Register_login.register_google used to overwrite the user's
stored password with `${username}nutenai` on every Google login, and return
it to the frontend. Anyone who knew the email could derive the password and
log in via /oauth/token/. That code path was removed, but the predictable
hashes are still on file.

This command checks every user, and for any whose stored password matches
the deterministic pattern, calls set_unusable_password(). They keep working
fine via Google sign-in (which no longer touches the password column). To
use username/password again they must go through forgot-password.

Idempotent — safe to re-run. Dry-run mode is the default; pass --apply to
actually invalidate.
"""
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Invalidate users whose stored password matches the legacy ${username}nutenai pattern."

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Actually invalidate passwords. Without this flag, only reports.",
        )
        parser.add_argument(
            "--batch-size",
            type=int,
            default=500,
            help="Iterate users in batches of this size (default 500).",
        )

    def handle(self, *args, **opts):
        User = get_user_model()
        apply = opts["apply"]
        batch_size = opts["batch_size"]

        total = User.objects.count()
        self.stdout.write(f"Scanning {total} users for legacy predictable password pattern...")

        affected_ids = []
        skipped_unusable = 0
        scanned = 0

        # iterator() avoids loading all users into memory at once
        for user in User.objects.iterator(chunk_size=batch_size):
            scanned += 1
            if not user.has_usable_password():
                skipped_unusable += 1
                continue
            try:
                if user.check_password(f"{user.username}nutenai"):
                    affected_ids.append(user.id)
            except Exception as exc:  # corrupt hash, missing salt etc.
                self.stderr.write(f"  user_id={user.id} username={user.username}: {exc}")
            if scanned % 1000 == 0:
                self.stdout.write(f"  ...scanned {scanned}/{total}, matched so far: {len(affected_ids)}")

        self.stdout.write(
            self.style.WARNING(
                f"\nMatched {len(affected_ids)} users with predictable passwords "
                f"(scanned {scanned}, skipped {skipped_unusable} already-unusable)."
            )
        )

        if not affected_ids:
            self.stdout.write(self.style.SUCCESS("Nothing to do."))
            return

        if not apply:
            self.stdout.write(
                "\nDry run — pass --apply to invalidate. Affected user IDs (first 50):"
            )
            self.stdout.write("  " + ", ".join(str(i) for i in affected_ids[:50]))
            return

        # Use update + set_unusable_password() shape. Django's
        # set_unusable_password sets password to "!<random>" which fails any
        # check_password() call.
        invalidated = 0
        for user in User.objects.filter(id__in=affected_ids).iterator(chunk_size=batch_size):
            user.set_unusable_password()
            user.save(update_fields=["password"])
            invalidated += 1
            if invalidated % 500 == 0:
                self.stdout.write(f"  ...invalidated {invalidated}/{len(affected_ids)}")

        self.stdout.write(
            self.style.SUCCESS(
                f"Invalidated {invalidated} predictable-password users. "
                "Affected accounts can still sign in via Google; "
                "they must use forgot-password for username/password login."
            )
        )
