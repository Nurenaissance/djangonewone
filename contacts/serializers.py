from rest_framework import serializers
from .models import Contact
import re

class ContactSerializer(serializers.ModelSerializer):
    class Meta:
        model = Contact
        fields = "__all__"
    
    def validate_phone(self, value):
        """Custom validation for phone number"""
        # Remove special characters and keep only digits
        cleaned_phone = re.sub(r'\D', '', value)

        # if len(cleaned_phone) < 10:
        #     raise serializers.ValidationError("Phone number must have at least 10 digits.")

        # if len(cleaned_phone) == 10:
        #     cleaned_phone = f"91{cleaned_phone}"  # Add country code if needed

        # if not cleaned_phone.startswith("91") or len(cleaned_phone) != 12:
        #     raise serializers.ValidationError("Invalid phone number format. Must be 10 digits or 12 digits with '91'.")

        # return cleaned_phone

        # Accept any E.164 number rather than a hand-maintained whitelist.
        #
        # This previously allowed only '91' + 10 and '971' + 9 digits. Every
        # other country raised ValidationError, so addContact() failed and no
        # Contact row was created. The conversation still landed in
        # interaction_conversation, but direct chat joins conversations to
        # contacts, so the thread was invisible there. Notifications read off
        # the socket emit and never touch contacts, which is why foreign
        # numbers appeared in notifications and nowhere else.
        #
        # E.164 permits at most 15 digits including the country code; 8 is below
        # any real international subscriber number, so it still rejects junk.
        if len(cleaned_phone) == 10:
            # No country code present. This platform is India-first, so keep
            # the long-standing default rather than guessing.
            return f"91{cleaned_phone}"

        if 8 <= len(cleaned_phone) <= 15:
            return cleaned_phone

        raise serializers.ValidationError(
            "Invalid phone number. Expected 8-15 digits including the country "
            "code (E.164), or 10 digits for an Indian number."
        )
