from django.db import models
from django.contrib.contenttypes.models import ContentType
from django.contrib.contenttypes.fields import GenericForeignKey
from tenant.models import Tenant 
from django.utils import timezone
from contacts.models import Contact
from simplecrm.models import CustomUser

# we are using it, it stores all the conversation happening to our bot
class Conversation(models.Model):
    contact_id = models.CharField(max_length=255, db_index=True)
    message_text = models.TextField(null=True, blank=True)
    encrypted_message_text = models.BinaryField(null=True, blank=True)

    # Media support fields (existing)
    message_type = models.CharField(
        max_length=20, null=True, blank=True,
        help_text="text, image, video, audio, voice, document, sticker, location, contacts, interactive, reaction, order, system, unsupported",
    )
    media_url = models.URLField(max_length=500, null=True, blank=True, help_text="Resolved URL after we download the media")
    media_caption = models.TextField(null=True, blank=True, help_text="Caption for image/video/document")
    media_filename = models.CharField(max_length=255, null=True, blank=True, help_text="Original filename")
    thumbnail_url = models.URLField(max_length=500, null=True, blank=True, help_text="Thumbnail URL for videos")

    # WhatsApp message metadata — added 2026-05 to support reactions/replies/full media coverage
    wa_message_id = models.CharField(
        max_length=255, null=True, blank=True, db_index=True,
        help_text="Meta-issued message ID (used for status updates + reaction targeting)",
    )
    media_id = models.CharField(
        max_length=255, null=True, blank=True,
        help_text="Meta media ID (token to download from Meta /MEDIA_ID before we resolve to media_url)",
    )
    mime_type = models.CharField(max_length=128, null=True, blank=True)

    # Reply quotes ("message tagged")
    quoted_message_id = models.CharField(
        max_length=255, null=True, blank=True, db_index=True,
        help_text="wa_message_id of the message this one is replying to",
    )

    # Reactions
    # For type='reaction' rows: who/what they reacted with
    reaction_target_id = models.CharField(
        max_length=255, null=True, blank=True, db_index=True,
        help_text="If this row is itself a reaction event, the wa_message_id of the original message",
    )
    reaction_emoji = models.CharField(max_length=32, null=True, blank=True)
    # For any row: cumulative list of reactions other users have left ON this message
    reactions = models.JSONField(
        default=list, blank=True,
        help_text="[{from, emoji, timestamp}] reactions left on this message by users",
    )

    # Variant flags
    is_voice = models.BooleanField(default=False, help_text="True for voice notes (audio.voice=true), false for audio files")
    is_animated = models.BooleanField(default=False, help_text="True for animated stickers")
    forwarded = models.BooleanField(default=False)
    frequently_forwarded = models.BooleanField(default=False)

    # Per-message delivery status (sent → delivered → read → failed).
    # Updated by Node's webhook statuses handler keyed on wa_message_id.
    # NULL for inbound messages — only outbound messages have a status from Meta.
    status = models.CharField(
        max_length=20, null=True, blank=True, db_index=True,
        help_text="Outbound message status from Meta: sent, delivered, read, failed, deleted",
    )
    status_error_code = models.IntegerField(null=True, blank=True, help_text="Meta error code on failed status")
    status_updated_at = models.DateTimeField(null=True, blank=True)

    # Type-specific payloads as JSON
    location_data = models.JSONField(null=True, blank=True, help_text="{latitude, longitude, name, address}")
    contacts_data = models.JSONField(null=True, blank=True, help_text="Array of vCard contacts shared")
    interactive_data = models.JSONField(null=True, blank=True, help_text="{type, id, title, parsed_response} for button_reply/list_reply/nfm_reply")
    referred_product = models.JSONField(null=True, blank=True, help_text="Catalog product the user clicked into the chat from")
    order_data = models.JSONField(null=True, blank=True, help_text="Cart submission from a catalog message")

    sender = models.CharField(max_length=50)
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, null=True, blank=True)
    source = models.CharField(max_length=255, db_index=True)
    date_time = models.DateTimeField(null=True, blank=True, db_index=True)
    business_phone_number_id = models.CharField(max_length=255, null=True, blank=True, db_index=True)
    mapped = models.BooleanField(default=False)
    user = models.ForeignKey(CustomUser, on_delete=models.CASCADE, blank=True, null=True, related_name='interaction_conversations')

    class Meta:
        indexes = [
            models.Index(fields=['contact_id', 'business_phone_number_id', 'source'], name='conv_contact_bpid_source_idx'),
            models.Index(fields=['contact_id', 'date_time'], name='conv_contact_datetime_idx'),
            models.Index(fields=['tenant', 'date_time'], name='conv_tenant_datetime_idx'),
        ]

    def __str__(self):
        return f"Conversation ID: {self.id}, Contact ID: {self.contact_id}, Sender: {self.sender}"


# not using
class Group(models.Model):
    name = models.CharField(max_length=255)
    members = models.ManyToManyField(Contact, related_name='groups')
    date_created = models.DateTimeField(auto_now_add=True)
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, null=True, blank=True)

    def __str__(self):
        return f"Group ID: {self.id}, Name: {self.name}, Members: {self.members.count()}"


class PendingConversationTask(models.Model):
    """
    Database-backed queue for conversation saves when Celery/Redis is unavailable.
    Ensures no message is ever lost - provides guaranteed delivery.

    Workflow:
    1. If Redis/Celery fails, task is queued here
    2. Management command processes pending tasks periodically
    3. On success, task marked completed; on failure, retried up to max_attempts
    """
    PENDING = 'pending'
    PROCESSING = 'processing'
    COMPLETED = 'completed'
    FAILED = 'failed'

    STATUS_CHOICES = [
        (PENDING, 'Pending'),
        (PROCESSING, 'Processing'),
        (COMPLETED, 'Completed'),
        (FAILED, 'Failed'),
    ]

    # Task data
    payload = models.JSONField(help_text='Serialized conversation payload')
    encryption_key = models.TextField(help_text='Base64 encoded encryption key')

    # Status tracking
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=PENDING, db_index=True)
    attempts = models.IntegerField(default=0)
    max_attempts = models.IntegerField(default=5)

    # Error tracking
    last_error = models.TextField(blank=True, null=True)

    # Timestamps
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)
    processed_at = models.DateTimeField(null=True, blank=True)

    # Metadata for tracking/debugging
    contact_id = models.CharField(max_length=255, db_index=True, help_text='For tracking/debugging')
    tenant_id = models.CharField(max_length=100, db_index=True)
    message_count = models.IntegerField(default=0)

    class Meta:
        ordering = ['created_at']
        indexes = [
            models.Index(fields=['status', 'created_at']),
            models.Index(fields=['tenant_id', 'status']),
        ]
        verbose_name = 'Pending Conversation Task'
        verbose_name_plural = 'Pending Conversation Tasks'

    def __str__(self):
        return f"PendingTask {self.id} - {self.contact_id} ({self.status})"

    def mark_processing(self):
        """Mark task as being processed"""
        self.status = self.PROCESSING
        self.attempts += 1
        self.save(update_fields=['status', 'attempts', 'updated_at'])

    def mark_completed(self):
        """Mark task as successfully completed"""
        self.status = self.COMPLETED
        self.processed_at = timezone.now()
        self.save(update_fields=['status', 'processed_at', 'updated_at'])

    def mark_failed(self, error_message):
        """Mark task as failed"""
        self.last_error = str(error_message)[:1000]  # Truncate long errors
        if self.attempts >= self.max_attempts:
            self.status = self.FAILED
        else:
            self.status = self.PENDING  # Will retry
        self.save(update_fields=['status', 'last_error', 'updated_at'])

