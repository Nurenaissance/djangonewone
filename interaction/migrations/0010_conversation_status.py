"""Add per-message delivery status to Conversation.

Wires up the chat-UI read-receipt ticks (sent / delivered / read / failed)
that real WhatsApp users expect. Status comes from Meta's statuses webhook
events — Node updates these rows by wa_message_id after each status push.
"""
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("interaction", "0009_conversation_rich_media_and_reactions"),
    ]

    operations = [
        migrations.AddField(
            model_name="conversation",
            name="status",
            field=models.CharField(
                max_length=20, null=True, blank=True, db_index=True,
                help_text="Outbound message status from Meta: sent, delivered, read, failed, deleted",
            ),
        ),
        migrations.AddField(
            model_name="conversation",
            name="status_error_code",
            field=models.IntegerField(null=True, blank=True),
        ),
        migrations.AddField(
            model_name="conversation",
            name="status_updated_at",
            field=models.DateTimeField(null=True, blank=True),
        ),
    ]
