"""Add rich-media + reaction columns to Conversation.

Background: incoming WhatsApp messages had captions, filenames, reply quotes,
reactions, stickers, voice flags, location/contacts payloads being dropped on
the floor — saveMessage on the Node side only sent {text, sender}. Node now
emits structured entries (helpers/messageNormalizer.js + saveMessage extended
schema). This migration adds the columns to actually persist them.

All new columns are nullable / have defaults so the migration is safe on a
populated DB and the rollout doesn't require a synchronized Node+Django deploy.
"""
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("interaction", "0008_alter_conversation_business_phone_number_id_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="conversation",
            name="wa_message_id",
            field=models.CharField(
                max_length=255, null=True, blank=True, db_index=True,
                help_text="Meta-issued message ID (used for status updates + reaction targeting)",
            ),
        ),
        migrations.AddField(
            model_name="conversation",
            name="media_id",
            field=models.CharField(
                max_length=255, null=True, blank=True,
                help_text="Meta media ID (token to download from Meta /MEDIA_ID before we resolve to media_url)",
            ),
        ),
        migrations.AddField(
            model_name="conversation",
            name="mime_type",
            field=models.CharField(max_length=128, null=True, blank=True),
        ),
        migrations.AddField(
            model_name="conversation",
            name="quoted_message_id",
            field=models.CharField(
                max_length=255, null=True, blank=True, db_index=True,
                help_text="wa_message_id of the message this one is replying to",
            ),
        ),
        migrations.AddField(
            model_name="conversation",
            name="reaction_target_id",
            field=models.CharField(
                max_length=255, null=True, blank=True, db_index=True,
                help_text="If this row is itself a reaction event, the wa_message_id of the original message",
            ),
        ),
        migrations.AddField(
            model_name="conversation",
            name="reaction_emoji",
            field=models.CharField(max_length=32, null=True, blank=True),
        ),
        migrations.AddField(
            model_name="conversation",
            name="reactions",
            field=models.JSONField(
                default=list, blank=True,
                help_text="[{from, emoji, timestamp}] reactions left on this message by users",
            ),
        ),
        migrations.AddField(
            model_name="conversation",
            name="is_voice",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="conversation",
            name="is_animated",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="conversation",
            name="forwarded",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="conversation",
            name="frequently_forwarded",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="conversation",
            name="location_data",
            field=models.JSONField(null=True, blank=True),
        ),
        migrations.AddField(
            model_name="conversation",
            name="contacts_data",
            field=models.JSONField(null=True, blank=True),
        ),
        migrations.AddField(
            model_name="conversation",
            name="interactive_data",
            field=models.JSONField(null=True, blank=True),
        ),
        migrations.AddField(
            model_name="conversation",
            name="referred_product",
            field=models.JSONField(null=True, blank=True),
        ),
        migrations.AddField(
            model_name="conversation",
            name="order_data",
            field=models.JSONField(null=True, blank=True),
        ),
    ]
