# Creates the PendingConversationTask table (Tier-3 durable save queue).
# Hand-written to add ONLY this model; a plain makemigrations would also emit
# unrelated no-op Alter operations on existing conversation fields (model drift).
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('interaction', '0010_conversation_status'),
    ]

    operations = [
        migrations.CreateModel(
            name='PendingConversationTask',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('payload', models.JSONField(help_text='Serialized conversation payload')),
                ('encryption_key', models.TextField(help_text='Base64 encoded encryption key')),
                ('status', models.CharField(choices=[('pending', 'Pending'), ('processing', 'Processing'), ('completed', 'Completed'), ('failed', 'Failed')], db_index=True, default='pending', max_length=20)),
                ('attempts', models.IntegerField(default=0)),
                ('max_attempts', models.IntegerField(default=5)),
                ('last_error', models.TextField(blank=True, null=True)),
                ('created_at', models.DateTimeField(auto_now_add=True, db_index=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('processed_at', models.DateTimeField(blank=True, null=True)),
                ('contact_id', models.CharField(db_index=True, help_text='For tracking/debugging', max_length=255)),
                ('tenant_id', models.CharField(db_index=True, max_length=100)),
                ('message_count', models.IntegerField(default=0)),
            ],
            options={
                'verbose_name': 'Pending Conversation Task',
                'verbose_name_plural': 'Pending Conversation Tasks',
                'ordering': ['created_at'],
            },
        ),
        migrations.AddIndex(
            model_name='pendingconversationtask',
            index=models.Index(fields=['status', 'created_at'], name='interaction_status_59dc68_idx'),
        ),
        migrations.AddIndex(
            model_name='pendingconversationtask',
            index=models.Index(fields=['tenant_id', 'status'], name='interaction_tenant__f59cae_idx'),
        ),
    ]
