from rest_framework import generics, status
from rest_framework.response import Response
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from django.db.models import Q, Max
from .models import InterviewResponse
from .serializers import InterviewResponseSerializer, InterviewResponseCreateSerializer
from tenant.models import Tenant
from interaction.models import Conversation
from contacts.models import Contact
from datetime import datetime, timedelta
from collections import defaultdict
import logging
import re

logger = logging.getLogger(__name__)


def detect_language_from_text(text):
    """Map a piece of text to an interview language code (en/hi/as) by script
    block. The interview flow's BOT prompts are pre-translated per language,
    so the dominant script of any bot message is a reliable signal of which
    language the user picked. Returns None when no script clearly dominates.
    """
    if not text:
        return None
    devanagari = bengali = latin = 0
    for ch in text:
        cp = ord(ch)
        if 0x0900 <= cp <= 0x097F:
            devanagari += 1
        elif 0x0980 <= cp <= 0x09FF:
            bengali += 1
        elif ch.isascii() and ch.isalpha():
            latin += 1
    # Need a small floor so a stray "Q1" prefix doesn't flip an Assamese
    # bubble to English.
    if devanagari >= 3 and devanagari >= bengali:
        return 'hi'
    if bengali >= 3 and bengali >= devanagari:
        return 'as'
    if latin >= 3:
        return 'en'
    return None


# ============================================================================
# TAB DEFINITIONS — single source of truth for dashboard tabs
# ============================================================================
TAB_DEFINITIONS = {
    'whatsapp': {
        'label': 'WhatsApp Interviews',
        'description': 'Interviews imported from WhatsApp conversations',
        'filter': {'flow_name': 'interviewdrishtee'},
    },
    'vidushi': {
        'label': 'Vidushi',
        'description': 'Vidushi interviews submitted via public form',
        'filter': {'flow_name': 'naad_2.0_interview', 'interview_type': 'vidushi'},
    },
    'maan_vidushi': {
        'label': 'Maan Vidushi',
        'description': 'Maan Vidushi interviews submitted via public form',
        'filter': {'flow_name': 'naad_2.0_interview', 'interview_type': 'maan_vidushi'},
    },
}


def apply_tab_filter(queryset, request):
    """
    Apply tab-based filtering to a queryset.
    Priority: ?tab= > ?flow_name= / ?interview_type= > default (whatsapp tab)
    Returns (filtered_queryset, cache_key_suffix).
    """
    tab = request.query_params.get('tab')
    if tab and tab in TAB_DEFINITIONS:
        filters = TAB_DEFINITIONS[tab]['filter']
        return queryset.filter(**filters), f"tab_{tab}"

    # Legacy: explicit flow_name / interview_type params
    flow_name = request.query_params.get('flow_name')
    interview_type = request.query_params.get('interview_type')

    if flow_name:
        return queryset.filter(flow_name=flow_name), f"flow_{flow_name}"
    if interview_type:
        interview_types = interview_type.split(',')
        # Also filter by flow_name to exclude WhatsApp imports that have
        # interview_type='vidushi' as the model default
        return queryset.filter(
            interview_type__in=interview_types,
            flow_name='naad_2.0_interview'
        ), f"itype_{'_'.join(interview_types)}"

    # Default: WhatsApp tab
    filters = TAB_DEFINITIONS['whatsapp']['filter']
    return queryset.filter(**filters), "tab_whatsapp"


class InterviewResponseListView(generics.ListAPIView):
    """
    GET /interviews/responses/
    Fetch all interview responses for a tenant
    Requires X-Tenant-Id header
    """
    serializer_class = InterviewResponseSerializer

    def get_queryset(self):
        tenant_id = self.request.headers.get('X-Tenant-Id') or self.request.headers.get('X-Tenant-ID')

        if not tenant_id:
            return InterviewResponse.objects.none()

        # Base queryset filtered by tenant
        queryset = InterviewResponse.objects.filter(
            tenant_id=tenant_id
        ).select_related('tenant')

        # Apply tab/flow/interview_type filter
        queryset, _ = apply_tab_filter(queryset, self.request)

        # Optional filtering by phone number
        phone_no = self.request.query_params.get('phone_no')
        if phone_no:
            queryset = queryset.filter(phone_no=phone_no)

        # Optional filtering by status
        status_filter = self.request.query_params.get('status')
        if status_filter:
            queryset = queryset.filter(status=status_filter)

        # Deduplicate: show only the latest entry per phone number
        # (the import creates multiple session entries per phone)
        # Use ?all_sessions=true to see every session entry
        show_all = self.request.query_params.get('all_sessions', 'false').lower() == 'true'
        if not show_all:
            latest_ids = queryset.values('phone_no').annotate(
                latest_id=Max('id')
            ).values_list('latest_id', flat=True)
            queryset = queryset.filter(id__in=latest_ids)

        return queryset.order_by('-timestamp')


class InterviewResponseCreateView(generics.CreateAPIView):
    """
    POST /interviews/responses/
    Create a new interview response
    Requires X-Tenant-Id header
    Body: {
        "phone_no": "919999999999",
        "candidate_name": "John Doe",
        "name": "John",
        "address": "123 Main St",
        "calibration": "passed",
        "status": "completed",
        "question1": "audio_url_or_media_id_1",
        "question2": "audio_url_or_media_id_2",
        "question3": "audio_url_or_media_id_3",
        "question4": "audio_url_or_media_id_4"
    }
    """
    serializer_class = InterviewResponseCreateSerializer

    def create(self, request, *args, **kwargs):
        tenant_id = request.headers.get('X-Tenant-Id') or request.headers.get('X-Tenant-ID')

        if not tenant_id:
            return Response(
                {"error": "X-Tenant-Id header is required"},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            tenant = Tenant.objects.get(id=tenant_id)
        except Tenant.DoesNotExist:
            return Response(
                {"error": f"Tenant {tenant_id} not found"},
                status=status.HTTP_404_NOT_FOUND
            )

        # Add tenant to request data
        data = request.data.copy()
        data['tenant'] = tenant.id
        if 'flow_name' not in data:
            data['flow_name'] = 'interviewdrishtee'

        serializer = self.get_serializer(data=data)
        serializer.is_valid(raise_exception=True)
        self.perform_create(serializer)

        logger.info(f"Interview response created for phone: {data.get('phone_no')} in tenant: {tenant_id}")

        return Response(
            {
                "message": "Interview response saved successfully",
                "data": serializer.data
            },
            status=status.HTTP_201_CREATED
        )


class InterviewResponseDetailView(generics.RetrieveUpdateDestroyAPIView):
    """
    GET/PUT/DELETE /interviews/responses/<id>/
    Retrieve, update, or delete a specific interview response
    Requires X-Tenant-Id header
    """
    serializer_class = InterviewResponseSerializer

    def get_queryset(self):
        tenant_id = self.request.headers.get('X-Tenant-Id') or self.request.headers.get('X-Tenant-ID')
        if not tenant_id:
            return InterviewResponse.objects.none()

        return InterviewResponse.objects.filter(tenant_id=tenant_id)


@api_view(['POST'])
def save_interview_from_flow(request):
    """
    POST /interviews/save-from-flow/
    Save interview response from WhatsApp flow execution
    This endpoint is called by the WhatsApp bot when flow completes

    Body: {
        "phone_no": "919999999999",
        "tenant_id": "ehgymjv",
        "variables": {
            "name": "John",
            "address": "123 Main St",
            "candidate_name": "John Doe",
            "calibration": "passed",
            "question1": "media_id_1",
            "question2": "media_id_2",
            "question3": "media_id_3",
            "question4": "media_id_4"
        },
        "status": "completed"
    }
    """
    try:
        phone_no = request.data.get('phone_no')
        tenant_id = request.data.get('tenant_id') or request.headers.get('X-Tenant-Id')
        variables = request.data.get('variables', {})
        status_value = request.data.get('status', 'completed')

        if not phone_no or not tenant_id:
            return Response(
                {"error": "phone_no and tenant_id are required"},
                status=status.HTTP_400_BAD_REQUEST
            )

        tenant = Tenant.objects.get(id=tenant_id)

        # Create interview response
        interview_response = InterviewResponse.objects.create(
            phone_no=phone_no,
            tenant=tenant,
            flow_name='interviewdrishtee',
            candidate_name=variables.get('candidate_name', ''),
            name=variables.get('name', ''),
            address=variables.get('address', ''),
            calibration=variables.get('calibration', ''),
            status=status_value,
            question1=variables.get('question1', ''),
            question2=variables.get('question2', ''),
            question3=variables.get('question3', ''),
            question4=variables.get('question4', '')
        )

        serializer = InterviewResponseSerializer(interview_response)

        logger.info(f"Interview response saved from flow for {phone_no}")

        return Response(
            {
                "message": "Interview response saved successfully",
                "data": serializer.data
            },
            status=status.HTTP_201_CREATED
        )

    except Tenant.DoesNotExist:
        return Response(
            {"error": f"Tenant {tenant_id} not found"},
            status=status.HTTP_404_NOT_FOUND
        )
    except Exception as e:
        logger.error(f"Error saving interview from flow: {str(e)}")
        return Response(
            {"error": str(e)},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR
        )


@api_view(['GET'])
def interview_stats(request):
    """
    GET /interviews/stats/
    Get statistics for interview responses
    Requires X-Tenant-Id header

    Returns user-friendly stats for non-technical dashboard users
    OPTIMIZED: Uses caching to prevent worker timeouts
    """
    from django.core.cache import cache
    from django.db.models import Count

    tenant_id = request.headers.get('X-Tenant-Id') or request.headers.get('X-Tenant-ID')
    if not tenant_id:
        return Response(
            {"error": "X-Tenant-Id header is required"},
            status=status.HTTP_400_BAD_REQUEST
        )

    # Base filter by tenant
    base_qs = InterviewResponse.objects.filter(tenant_id=tenant_id)

    # Apply tab/flow/interview_type filter and get cache key suffix
    base_qs, cache_suffix = apply_tab_filter(base_qs, request)
    cache_key = f"interview_stats_{tenant_id}_{cache_suffix}"

    # Try to get from cache first (5 minute TTL)
    cached_stats = cache.get(cache_key)
    if cached_stats:
        logger.info(f"Returning cached stats for tenant {tenant_id}")
        return Response(cached_stats)

    try:

        # Get counts efficiently in single aggregation query
        stats_aggregate = base_qs.aggregate(
            total_count=Count('id'),
            unique_phones=Count('phone_no', distinct=True)
        )

        total_imported_sessions = stats_aggregate['total_count'] or 0
        unique_imported_numbers = stats_aggregate['unique_phones'] or 0

        # Status breakdown using efficient aggregation
        # Deduplicated: count unique phones per status (not total rows)
        status_counts_qs = base_qs.values('status').annotate(count=Count('phone_no', distinct=True))
        status_counts = {item['status']: item['count'] for item in status_counts_qs}

        stats_data = {
            # Core interview stats — unique candidates (deduplicated)
            "total_interviews": unique_imported_numbers,
            "unique_candidates": unique_imported_numbers,
            "status_breakdown": status_counts,

            # Raw session count for reference
            "total_sessions": total_imported_sessions,

            # Legacy fields for backward compatibility
            "total_responses": unique_imported_numbers,
            "unique_numbers": unique_imported_numbers,
        }

        # Cache for 5 minutes
        cache.set(cache_key, stats_data, 300)

        logger.info(f"Computed and cached stats for tenant {tenant_id}: {total_imported_sessions} interviews")
        return Response(stats_data)

    except Exception as e:
        logger.error(f"Error in interview_stats for tenant {tenant_id}: {str(e)}", exc_info=True)
        # Return minimal stats on error to prevent complete failure
        return Response({
            "total_interviews": 0,
            "unique_candidates": 0,
            "status_breakdown": {},
            "total_responses": 0,
            "unique_numbers": 0,
            "error": "Stats temporarily unavailable"
        }, status=status.HTTP_200_OK)


@api_view(['GET'])
@permission_classes([AllowAny])
def dashboard_tabs(request):
    """
    GET /interviews/dashboard/tabs/
    Returns tab configuration with counts for the interview dashboard.
    Defaults tenant to 'ehgymjv' if X-Tenant-Id header not provided.
    """
    from django.core.cache import cache
    from django.db.models import Count

    tenant_id = (
        request.headers.get('X-Tenant-Id')
        or request.headers.get('X-Tenant-ID')
        or 'ehgymjv'
    )

    cache_key = f"dashboard_tabs_{tenant_id}"
    cached = cache.get(cache_key)
    if cached:
        return Response(cached)

    tabs = []
    for key, defn in TAB_DEFINITIONS.items():
        # Count unique phone numbers (not total rows) to match deduplicated list view
        count = InterviewResponse.objects.filter(
            tenant_id=tenant_id, **defn['filter']
        ).values('phone_no').distinct().count()
        tabs.append({
            'key': key,
            'label': defn['label'],
            'description': defn['description'],
            'count': count,
        })

    data = {'tabs': tabs, 'default_tab': 'whatsapp'}
    cache.set(cache_key, data, 300)  # 5 min TTL
    return Response(data)


# Helper functions for import
def extract_phone_number(contact_id):
    """Clean phone number"""
    phone = re.sub(r'\D', '', contact_id)
    if len(phone) == 10:
        return f"91{phone}"
    return phone


def group_into_sessions(conversations, session_gap_hours=2):
    """
    Group conversations into sessions based on time gaps
    If gap between messages > session_gap_hours, start new session
    """
    if not conversations:
        return []

    sessions = []
    current_session = []
    last_timestamp = None

    for conv in conversations:
        if not conv.date_time:
            continue

        # If first message or gap is large, start new session
        if last_timestamp is None or (conv.date_time - last_timestamp) > timedelta(hours=session_gap_hours):
            if current_session:
                sessions.append(current_session)
            current_session = [conv]
        else:
            current_session.append(conv)

        last_timestamp = conv.date_time

    # Add last session
    if current_session:
        sessions.append(current_session)

    return sessions


def extract_session_data(session_conversations, all_session_messages=None):
    """
    Extract audio and text data from a session by analyzing bot questions
    Maps user responses to the correct variable based on the preceding bot question
    """
    data = {
        'audio_urls': [],
        'text_messages': [],
        'timestamps': [],
        'calibration_audio': None,
        'calibration_text': None,
        # New: properly mapped fields based on bot questions
        'name': '',
        'name_audio': '',
        'address': '',
        'address_audio': '',
        'question1': '',
        'question2': '',
        'question3': '',
        'question4': '',
        'mapped_responses': {},  # variable_name -> response
    }

    # Keywords to identify which question the bot is asking
    QUESTION_KEYWORDS = {
        'name': ['name', 'naam', 'नाम', 'your name', 'apna naam'],
        'address': ['address', 'pata', 'पता', 'location', 'village', 'city', 'where do you live'],
        'calibration': ['calibration', 'calib', 'test', 'count', '1 to 10', '1 se 10'],
        'question1': ['question 1', 'question1', 'first question', 'pehla sawal', 'Q1'],
        'question2': ['question 2', 'question2', 'second question', 'dusra sawal', 'Q2'],
        'question3': ['question 3', 'question3', 'third question', 'teesra sawal', 'Q3'],
        'question4': ['question 4', 'question4', 'fourth question', 'chautha sawal', 'Q4'],
    }

    # Track what the bot last asked
    last_bot_question_type = None
    response_index = 0  # Fallback: sequential index if we can't identify from bot message

    for conv in session_conversations:
        if conv.date_time:
            data['timestamps'].append(conv.date_time)

        # Bot message - identify what question was asked
        if conv.sender == 'bot' and conv.message_text:
            msg_lower = conv.message_text.lower()
            # Try to identify the question type from bot message
            for qtype, keywords in QUESTION_KEYWORDS.items():
                if any(kw in msg_lower for kw in keywords):
                    last_bot_question_type = qtype
                    break
            else:
                # Couldn't identify, use sequential order
                last_bot_question_type = None

        # User response
        elif conv.sender == 'user':
            response_value = None
            response_type = 'text'

            # Accept both 'audio' (legacy) and 'voice' (post-normalizer) types.
            # New Node writer leaves media_url NULL and only stores media_id —
            # fall back to the public media proxy in that case so the dashboard
            # gets a resolvable URL.
            audio_msg = conv.message_type in ('audio', 'voice')
            audio_url = conv.media_url
            if audio_msg and not audio_url and getattr(conv, 'media_id', None):
                bpid = getattr(conv, 'business_phone_number_id', '') or ''
                audio_url = f"https://webhook.nuren.ai/media/{conv.media_id}?bpid={bpid}"

            if audio_msg and audio_url:
                response_value = audio_url
                response_type = 'audio'
                data['audio_urls'].append(audio_url)
            elif conv.message_text:
                response_value = conv.message_text
                response_type = 'text'
                data['text_messages'].append(conv.message_text)

            if response_value:
                # Map to the correct field
                if last_bot_question_type:
                    # We know what the bot asked
                    if last_bot_question_type == 'name':
                        if response_type == 'audio':
                            data['name_audio'] = response_value
                        else:
                            data['name'] = response_value[:200]
                    elif last_bot_question_type == 'address':
                        if response_type == 'audio':
                            data['address_audio'] = response_value
                        else:
                            data['address'] = response_value
                    elif last_bot_question_type == 'calibration':
                        if response_type == 'audio':
                            data['calibration_audio'] = response_value
                        else:
                            data['calibration_text'] = response_value
                    elif last_bot_question_type in ['question1', 'question2', 'question3', 'question4']:
                        data[last_bot_question_type] = response_value

                    data['mapped_responses'][last_bot_question_type] = response_value
                    last_bot_question_type = None  # Reset after mapping
                else:
                    # Fallback: use sequential order
                    # Order: name, address, calibration, q1, q2, q3, q4
                    FALLBACK_ORDER = ['name', 'address', 'calibration', 'question1', 'question2', 'question3', 'question4']
                    if response_index < len(FALLBACK_ORDER):
                        field = FALLBACK_ORDER[response_index]
                        if field == 'name':
                            if response_type == 'audio':
                                data['name_audio'] = response_value
                            else:
                                data['name'] = response_value[:200]
                        elif field == 'address':
                            if response_type == 'audio':
                                data['address_audio'] = response_value
                            else:
                                data['address'] = response_value
                        elif field == 'calibration':
                            if response_type == 'audio':
                                data['calibration_audio'] = response_value
                            else:
                                data['calibration_text'] = response_value
                        else:
                            data[field] = response_value
                    response_index += 1

    return data


@api_view(['POST', 'GET'])
@permission_classes([AllowAny])
def import_from_direct_chat(request):
    """
    POST/GET /interviews/import-from-chat/
    Import interview data from Direct Chat conversations
    Creates separate entries for each conversation session

    OPTIMIZED: Uses bulk operations for speed. Safe to call repeatedly - only imports NEW data.

    Query params or Body:
        tenant_id: Tenant ID (default: ehgymjv)
        session_gap_hours: Hours between sessions (default: 2)
        force_reimport: Set to 'true' to delete ALL existing data and re-import fresh

    Returns:
        {
            "success": true,
            "imported_count": 71,
            "skipped_count": 29,
            "total_sessions": 100,
            "message": "Import completed successfully"
        }
    """
    try:
        # Get parameters
        if request.method == 'POST':
            tenant_id = request.data.get('tenant_id', 'ehgymjv')
            session_gap_hours = int(request.data.get('session_gap_hours', 2))
            force_reimport = str(request.data.get('force_reimport', 'false')).lower() == 'true'
        else:
            tenant_id = request.query_params.get('tenant_id', 'ehgymjv')
            session_gap_hours = int(request.query_params.get('session_gap_hours', 2))
            force_reimport = request.query_params.get('force_reimport', 'false').lower() == 'true'

        # Get tenant
        try:
            tenant = Tenant.objects.get(id=tenant_id)
        except Tenant.DoesNotExist:
            return Response(
                {"success": False, "error": f"Tenant {tenant_id} not found"},
                status=status.HTTP_404_NOT_FOUND
            )

        # If force_reimport, delete existing data
        deleted_count = 0
        if force_reimport:
            deleted_count = InterviewResponse.objects.filter(
                tenant=tenant, flow_name='interviewdrishtee'
            ).delete()[0]
            logger.info(f"Import: Deleted {deleted_count} existing entries")

        # Get existing session timestamps to skip (for incremental import)
        existing_sessions = set()
        if not force_reimport:
            existing_sessions = set(
                InterviewResponse.objects.filter(
                    tenant=tenant,
                    flow_name='interviewdrishtee',
                    session_timestamp__isnull=False,
                ).values_list('phone_no', 'session_timestamp')
            )

        # Get user conversations only (simpler and faster).
        # NOTE: media_id + business_phone_number_id are pulled so we can fall
        # back to the Node media-proxy URL for messages saved by the post-
        # cutover writer (which stores only media_id, leaves media_url NULL).
        conversations = list(Conversation.objects.filter(
            tenant=tenant, sender='user'
        ).order_by('contact_id', 'date_time').values(
            'contact_id', 'date_time', 'message_type', 'media_url', 'message_text',
            'media_caption', 'media_id', 'business_phone_number_id'
        ))

        # Build phone → language map by sampling BOT message scripts.
        # The interview flow's bot prompts are pre-translated per language,
        # so a bot bubble's dominant Unicode block reliably indicates the
        # user's chosen language. Done as one extra query to keep the main
        # user-only loop unchanged.
        phone_to_language = {}
        try:
            bot_msgs = (
                Conversation.objects
                .filter(tenant=tenant, sender='bot')
                .exclude(message_text__isnull=True)
                .exclude(message_text='')
                .order_by('contact_id', '-date_time')
                .values('contact_id', 'message_text')
            )
            seen_per_phone = {}
            for row in bot_msgs.iterator():
                phone = extract_phone_number(row['contact_id'])
                if phone_to_language.get(phone):
                    continue  # already locked in
                seen_per_phone.setdefault(phone, 0)
                if seen_per_phone[phone] >= 5:
                    continue  # only sample first 5 bot msgs per phone
                seen_per_phone[phone] += 1
                lang = detect_language_from_text(row['message_text'])
                if lang:
                    phone_to_language[phone] = lang
        except Exception as e:
            logger.warning(f"Language detection skipped due to: {e}")

        logger.info(f"Import: Found {len(conversations)} user messages")

        # Group by phone
        phone_conversations = defaultdict(list)
        for conv in conversations:
            phone = extract_phone_number(conv['contact_id'])
            phone_conversations[phone].append(conv)

        # Pre-fetch contact names for all phones (FAST lookup)
        contact_names = {}
        try:
            contacts = Contact.objects.filter(tenant=tenant).values('phone', 'name')
            for c in contacts:
                if c['phone'] and c['name']:
                    # Normalize phone number for matching
                    clean_phone = extract_phone_number(c['phone'])
                    contact_names[clean_phone] = c['name']
        except Exception as e:
            logger.warning(f"Could not fetch contacts: {e}")

        logger.info(f"Import: Loaded {len(contact_names)} contact names")

        # Build all entries to create
        entries_to_create = []
        skipped_count = 0

        for phone, convs in phone_conversations.items():
            # Group into sessions based on time gaps
            sessions = []
            current_session = []
            last_timestamp = None

            for conv in convs:
                if not conv['date_time']:
                    continue
                if last_timestamp is None or (conv['date_time'] - last_timestamp) > timedelta(hours=session_gap_hours):
                    if current_session:
                        sessions.append(current_session)
                    current_session = [conv]
                else:
                    current_session.append(conv)
                last_timestamp = conv['date_time']

            if current_session:
                sessions.append(current_session)

            # Process each session
            for session in sessions:
                if not session:
                    continue

                timestamps = [c['date_time'] for c in session if c['date_time']]
                if not timestamps:
                    skipped_count += 1
                    continue

                session_start = min(timestamps)

                # Skip if already exists
                if (phone, session_start) in existing_sessions:
                    skipped_count += 1
                    continue

                # Extract audio URLs in order. Accept both legacy 'audio' and
                # new 'voice' message types, and synthesize a proxy URL from
                # media_id when the writer didn't populate media_url.
                audio_urls = []
                text_messages = []
                for conv in session:
                    mtype = conv.get('message_type')
                    if mtype in ('audio', 'voice'):
                        url = conv.get('media_url')
                        if not url and conv.get('media_id'):
                            bpid = conv.get('business_phone_number_id') or ''
                            url = f"https://webhook.nuren.ai/media/{conv['media_id']}?bpid={bpid}"
                        if url:
                            audio_urls.append(url)
                    if conv['message_text']:
                        text_messages.append(conv['message_text'])

                # Skip if no audio
                if not audio_urls:
                    skipped_count += 1
                    continue

                # Map audio to questions (NEW AUTOMATION: calibration, q1, q2, q3, q4)
                # Name and address questions removed from automation
                name_audio = ''  # No longer captured
                address_audio = ''  # No longer captured
                calibration_audio = audio_urls[0] if len(audio_urls) > 0 else ''
                question1 = audio_urls[1] if len(audio_urls) > 1 else ''
                question2 = audio_urls[2] if len(audio_urls) > 2 else ''
                question3 = audio_urls[3] if len(audio_urls) > 3 else ''
                question4 = audio_urls[4] if len(audio_urls) > 4 else ''

                # Get candidate name from Contact (primary source)
                candidate_name = contact_names.get(phone, '')

                # Fallback: get name from text messages if no contact name
                if not candidate_name:
                    for text in text_messages[:3]:
                        if text and 1 < len(text.split()) < 8 and len(text) < 100:
                            candidate_name = text.strip()[:200]
                            break

                entries_to_create.append(InterviewResponse(
                    phone_no=phone,
                    tenant=tenant,
                    flow_name='interviewdrishtee',
                    session_timestamp=session_start,  # Use session_timestamp for deduplication
                    candidate_name=candidate_name or phone,
                    name=candidate_name,
                    name_audio=name_audio,
                    address='',
                    address_audio=address_audio,
                    calibration=calibration_audio,
                    calibration_audio=calibration_audio,
                    status='completed',
                    question1=question1,
                    question2=question2,
                    question3=question3,
                    question4=question4,
                    language=phone_to_language.get(phone),
                ))

        # Bulk create all entries at once (FAST!)
        if entries_to_create:
            InterviewResponse.objects.bulk_create(entries_to_create, ignore_conflicts=True)

        imported_count = len(entries_to_create)
        unique_contacts = len(phone_conversations)

        # Get updated counts
        total_sessions = InterviewResponse.objects.filter(tenant=tenant, flow_name='interviewdrishtee').count()
        unique_numbers = InterviewResponse.objects.filter(tenant=tenant, flow_name='interviewdrishtee').values('phone_no').distinct().count()

        # Invalidate caches so dashboard reflects new data immediately
        from django.core.cache import cache
        cache.delete(f"interview_stats_{tenant_id}_tab_whatsapp")
        cache.delete(f"dashboard_tabs_{tenant_id}")

        message = f"Refresh complete! Added {imported_count} new sessions."
        if force_reimport:
            message = f"Full re-import done! {imported_count} sessions imported."

        return Response({
            "success": True,
            "message": message,
            "imported_count": imported_count,
            "skipped_count": skipped_count,
            "deleted_count": deleted_count,
            "total_interviews": unique_numbers,
            "total_sessions": total_sessions,
            "unique_candidates": unique_numbers,
            "unique_contacts_in_chat": unique_contacts,
        })

    except Exception as e:
        logger.error(f"Error importing from direct chat: {str(e)}")
        return Response(
            {
                "success": False,
                "error": str(e)
            },
            status=status.HTTP_500_INTERNAL_SERVER_ERROR
        )


# ============================================================================
# PUBLIC INTERVIEW PAGE ENDPOINTS (No authentication required)
# ============================================================================

@api_view(['POST'])
@permission_classes([AllowAny])
def public_interview_submit(request):
    """
    POST /public/interview/submit/
    Public endpoint for submitting interview responses from the web form
    No authentication or tenant required

    This endpoint:
    1. Accepts multipart form data with audio files
    2. Uploads audio files to Azure Blob Storage
    3. Creates an InterviewResponse record without tenant

    Form data:
        - phone_number: Candidate's phone number (required)
        - candidate_name: Candidate's full name (required)
        - interview_type: 'vidushi' or 'maan_vidushi' (required)
        - calibration_audio: Audio file for Q0 calibration (required)
        - part1_audio: Audio file for Part 1 questions (required)
        - part2_audio: Audio file for Part 2 questions (required)
        - submission_ip: IP address (optional)
        - user_agent: Browser user agent (optional)

    Returns:
        {
            "success": true,
            "message": "Interview submitted successfully",
            "data": {
                "id": 123,
                "phone_number": "919999999999",
                "candidate_name": "John Doe",
                "interview_type": "vidushi",
                "timestamp": "2026-02-03T14:30:22Z"
            }
        }
    """
    try:
        from .azure_storage import get_azure_storage_client

        # Validate required fields
        phone_number = request.data.get('phone_number')
        candidate_name = request.data.get('candidate_name')
        interview_type = request.data.get('interview_type')

        if not all([phone_number, candidate_name, interview_type]):
            return Response(
                {
                    "success": False,
                    "error": "phone_number, candidate_name, and interview_type are required"
                },
                status=status.HTTP_400_BAD_REQUEST
            )

        # Validate interview type
        if interview_type not in ['vidushi', 'maan_vidushi']:
            return Response(
                {
                    "success": False,
                    "error": "interview_type must be 'vidushi' or 'maan_vidushi'"
                },
                status=status.HTTP_400_BAD_REQUEST
            )

        # Hardcode tenant for all public interview submissions.
        # NOTE: Tenant's primary key field is `id` (a CharField), not
        # `tenant_id` — see tenant/models.py. Using `tenant_id=` here raised
        # FieldError ("Cannot resolve keyword 'tenant_id' into field") which
        # was caught by the bare `except Exception` at the bottom of the
        # view and surfaced as a generic 500 with the message "An unexpected
        # error occurred." That's the bug that was rejecting every Naad 2.0
        # interview submission.
        try:
            tenant = Tenant.objects.get(id='ehgymjv')
        except Tenant.DoesNotExist:
            logger.error("Tenant 'ehgymjv' not found in database")
            return Response(
                {
                    "success": False,
                    "error": "System configuration error. Please contact support."
                },
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

        # Get audio files from request
        calibration_audio_file = request.FILES.get('calibration_audio')
        part1_audio_file = request.FILES.get('part1_audio')
        part2_audio_file = request.FILES.get('part2_audio')
        introduction_audio_file = request.FILES.get('introduction_audio')  # optional

        if not all([calibration_audio_file, part1_audio_file, part2_audio_file]):
            return Response(
                {
                    "success": False,
                    "error": "All three audio files are required: calibration_audio, part1_audio, part2_audio"
                },
                status=status.HTTP_400_BAD_REQUEST
            )

        # Initialize Azure Storage client
        try:
            azure_client = get_azure_storage_client()
        except Exception as e:
            logger.error(f"Failed to initialize Azure Storage client: {e}")
            return Response(
                {
                    "success": False,
                    "error": "Storage service is not available. Please try again later."
                },
                status=status.HTTP_503_SERVICE_UNAVAILABLE
            )

        # Upload audio files to Azure Blob Storage
        calibration_url = azure_client.upload_audio_file(
            file_data=calibration_audio_file,
            candidate_name=candidate_name,
            interview_type=interview_type,
            part_name='calibration',
            file_extension='wav'
        )

        part1_url = azure_client.upload_audio_file(
            file_data=part1_audio_file,
            candidate_name=candidate_name,
            interview_type=interview_type,
            part_name='part1',
            file_extension='wav'
        )

        part2_url = azure_client.upload_audio_file(
            file_data=part2_audio_file,
            candidate_name=candidate_name,
            interview_type=interview_type,
            part_name='part2',
            file_extension='wav'
        )

        introduction_url = ''
        if introduction_audio_file:
            introduction_url = azure_client.upload_audio_file(
                file_data=introduction_audio_file,
                candidate_name=candidate_name,
                interview_type=interview_type,
                part_name='introduction',
                file_extension='wav'
            )

        # Check if all uploads succeeded
        if not all([calibration_url, part1_url, part2_url]):
            logger.error("One or more audio files failed to upload to Azure Storage")
            return Response(
                {
                    "success": False,
                    "error": "Failed to upload audio files. Please try again."
                },
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

        # Get optional metadata
        submission_ip = request.data.get('submission_ip') or request.META.get('REMOTE_ADDR')
        user_agent = request.data.get('user_agent') or request.META.get('HTTP_USER_AGENT')

        # Create InterviewResponse record (associated with hardcoded tenant)
        interview_response = InterviewResponse.objects.create(
            phone_no=phone_number,
            candidate_name=candidate_name,
            interview_type=interview_type,
            flow_name='naad_2.0_interview',
            calibration_audio=calibration_url,
            introduction_audio=introduction_url,
            part1_audio=part1_url,
            part2_audio=part2_url,
            status='completed',
            submission_ip=submission_ip,
            user_agent=user_agent,
            tenant=tenant  # Changed from tenant=None - now uses hardcoded 'ehgymjv' tenant
        )

        logger.info(
            f"Public interview submitted successfully: "
            f"phone={phone_number}, name={candidate_name}, type={interview_type}, id={interview_response.id}"
        )

        # Invalidate dashboard caches so new submission appears immediately
        from django.core.cache import cache
        tab_key = 'vidushi' if interview_type == 'vidushi' else 'maan_vidushi'
        cache.delete(f"interview_stats_ehgymjv_tab_{tab_key}")
        cache.delete("dashboard_tabs_ehgymjv")

        # Return success response
        return Response(
            {
                "success": True,
                "message": "Interview submitted successfully! Thank you for your response.",
                "data": {
                    "id": interview_response.id,
                    "phone_number": interview_response.phone_no,
                    "candidate_name": interview_response.candidate_name,
                    "interview_type": interview_response.interview_type,
                    "timestamp": interview_response.timestamp.isoformat(),
                    "audio_files": {
                        "calibration": calibration_url,
                        "part1": part1_url,
                        "part2": part2_url
                    }
                }
            },
            status=status.HTTP_201_CREATED
        )

    except Exception as e:
        logger.error(f"Error in public interview submission: {str(e)}", exc_info=True)
        return Response(
            {
                "success": False,
                "error": "An unexpected error occurred. Please try again later."
            },
            status=status.HTTP_500_INTERNAL_SERVER_ERROR
        )


@api_view(['POST'])
def file_upload_view(request):
    """
    POST /interviews/files/upload/

    Generic authenticated file upload. Drop-in replacement for the
    previous frontend-direct-to-Azure-Blob pattern used by
    src/azureUpload.jsx (flow-builder uploads, etc).

    Why this endpoint and not the public-employee one: this one requires
    a valid JWT (no entry in BYPASS_AUTH_PATHS), so it can't be abused
    by random clients on the open internet. It writes to the same MinIO
    backend used by interview submissions; objects are namespaced by
    tenant + user so different tenants don't collide.

    Form data:
        - file        the file blob (required, multipart)
        - user_id     optional, used in the storage key for traceability
        - tenant_id   optional, falls back to X-Tenant-Id header
        - prefix      optional, defaults to "flow_uploads"

    Returns:
        201 { "success": true, "url": "https://...media-store/.../file.ext" }
        400 on missing/invalid file
        500 on storage failure
    """
    try:
        from .azure_storage import get_azure_storage_client

        uploaded = request.FILES.get('file')
        if not uploaded:
            return Response(
                {"success": False, "error": "file is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Soft guard rail. MinIO handles large uploads fine but the gunicorn
        # worker timeout is 120s; flag obviously-out-of-scope payloads.
        max_bytes = 50 * 1024 * 1024  # 50 MB
        if uploaded.size and uploaded.size > max_bytes:
            return Response(
                {"success": False, "error": f"file too large (>{max_bytes // (1024 * 1024)} MB)"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        user_id = (request.data.get('user_id') or '').strip() or 'unknown_user'
        tenant_id = (
            (request.data.get('tenant_id') or '').strip()
            or request.headers.get('X-Tenant-Id')
            or request.headers.get('X-Tenant-ID')
            or 'unknown_tenant'
        )
        prefix_root = (request.data.get('prefix') or 'flow_uploads').strip() or 'flow_uploads'
        prefix = f"{prefix_root}/{tenant_id}/{user_id}"

        try:
            storage = get_azure_storage_client()
        except Exception as e:
            logger.error(f"Failed to initialize storage client: {e}")
            return Response(
                {"success": False, "error": "Storage service is not available. Please try again later."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        url = storage.upload_file(
            file_data=uploaded,
            prefix=prefix,
            original_filename=uploaded.name or 'upload',
            content_type=getattr(uploaded, 'content_type', None),
        )
        if not url:
            return Response(
                {"success": False, "error": "Upload failed. Please try again."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        logger.info(
            f"File uploaded: tenant={tenant_id}, user={user_id}, "
            f"size={uploaded.size}, url={url}"
        )
        return Response(
            {"success": True, "url": url},
            status=status.HTTP_201_CREATED,
        )

    except Exception as e:
        logger.error(f"Error in file_upload_view: {str(e)}", exc_info=True)
        return Response(
            {"success": False, "error": "An unexpected error occurred. Please try again later."},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )


@api_view(['POST'])
@permission_classes([AllowAny])
def public_candidate_audio_upload(request):
    """
    POST /interviews/public/candidate-upload/

    Per-part audio upload for the Naad 2.0 candidate flow (vidushi /
    maan_vidushi). Mirrors the employee upload pattern so the frontend
    can stream one part at a time with per-part retry — a single
    network blip only loses one part's upload, not the whole 17 minutes
    of recording.

    Form data:
        - audio:           the audio file blob (required, multipart)
        - phone_number:    candidate phone number (required, used in key)
        - candidate_name:  candidate name (required)
        - interview_type:  'vidushi' or 'maan_vidushi' (required)
        - part_name:       'calibration' | 'part1' | 'part2' (required)
        - file_extension:  defaults to 'webm'

    Returns:
        201 { success: true, url, part_name }
        400 on validation
        413 if body > Nginx cap (handled by Nginx itself, never reaches here)
        503 if storage init fails
        500 with the actual exception class on unexpected errors
    """
    try:
        from .azure_storage import get_azure_storage_client

        audio_file = request.FILES.get('audio')
        phone_number = (request.data.get('phone_number') or '').strip()
        candidate_name = (request.data.get('candidate_name') or '').strip()
        interview_type = (request.data.get('interview_type') or '').strip()
        part_name = (request.data.get('part_name') or '').strip()
        file_extension = (request.data.get('file_extension') or 'webm').lstrip('.').lower()

        if not audio_file:
            return Response(
                {"success": False, "error": "audio file is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not phone_number:
            return Response(
                {"success": False, "error": "phone_number is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not candidate_name:
            return Response(
                {"success": False, "error": "candidate_name is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if interview_type not in ('vidushi', 'maan_vidushi'):
            return Response(
                {"success": False, "error": "interview_type must be 'vidushi' or 'maan_vidushi'"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if part_name not in ('calibration', 'introduction', 'part1', 'part2'):
            return Response(
                {"success": False, "error": "part_name must be 'calibration', 'introduction', 'part1', or 'part2'"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            storage = get_azure_storage_client()
        except Exception as e:
            logger.error(f"Failed to initialize storage client: {e}")
            return Response(
                {
                    "success": False,
                    "error": "Storage service is currently unavailable. Please try again in a moment.",
                    "error_code": "STORAGE_INIT_FAILED",
                },
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        url = storage.upload_audio_file(
            file_data=audio_file,
            candidate_name=candidate_name,
            interview_type=interview_type,
            part_name=part_name,
            file_extension=file_extension,
        )
        if not url:
            return Response(
                {
                    "success": False,
                    "error": "Could not write the audio file to storage. Please try this part again.",
                    "error_code": "STORAGE_WRITE_FAILED",
                },
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        logger.info(
            f"Candidate audio uploaded: phone={phone_number}, "
            f"type={interview_type}, part={part_name}, url={url}"
        )
        return Response(
            {"success": True, "url": url, "part_name": part_name},
            status=status.HTTP_201_CREATED,
        )

    except Exception as e:
        # Surface the exception class to the client so the frontend can
        # show a specific message instead of "try again later" for every
        # different failure mode. Body text intentionally avoids leaking
        # tracebacks or internal paths.
        logger.error(f"Error in public_candidate_audio_upload: {str(e)}", exc_info=True)
        return Response(
            {
                "success": False,
                "error": f"Unexpected server error while uploading audio ({type(e).__name__}).",
                "error_code": "UNEXPECTED_ERROR",
            },
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )


@api_view(['POST'])
@permission_classes([AllowAny])
def public_interview_finalize(request):
    """
    POST /interviews/public/finalize/

    Final step of the Naad 2.0 candidate flow. After the frontend has
    uploaded all three audio parts to /interviews/public/candidate-upload/
    and received URLs back, this endpoint records the InterviewResponse
    row referencing those URLs. Tiny JSON body, virtually can't fail —
    keeps the high-risk surface (multipart audio) separate from the DB
    write.

    JSON body:
        - phone_number     (required)
        - candidate_name   (required)
        - interview_type   ('vidushi' | 'maan_vidushi')
        - calibration_url  (required)
        - part1_url        (required)
        - part2_url        (required)
        - submission_ip    (optional)
        - user_agent       (optional)

    Returns 201 on success with the new row's metadata.
    """
    try:
        phone_number = (request.data.get('phone_number') or '').strip()
        candidate_name = (request.data.get('candidate_name') or '').strip()
        interview_type = (request.data.get('interview_type') or '').strip()
        calibration_url = (request.data.get('calibration_url') or '').strip()
        part1_url = (request.data.get('part1_url') or '').strip()
        part2_url = (request.data.get('part2_url') or '').strip()
        introduction_url = (request.data.get('introduction_url') or '').strip()

        # Specific per-field validation messages — the frontend will
        # surface these verbatim.
        missing = [
            name for name, val in [
                ('phone_number', phone_number),
                ('candidate_name', candidate_name),
                ('interview_type', interview_type),
                ('calibration_url', calibration_url),
                ('part1_url', part1_url),
                ('part2_url', part2_url),
            ] if not val
        ]
        if missing:
            return Response(
                {"success": False, "error": f"Missing required field(s): {', '.join(missing)}"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if interview_type not in ('vidushi', 'maan_vidushi'):
            return Response(
                {"success": False, "error": "interview_type must be 'vidushi' or 'maan_vidushi'"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Hardcode tenant for all public interview submissions — same
        # pattern as the legacy /submit/ endpoint. Tenant PK is `id`,
        # NOT tenant_id (see tenant/models.py).
        try:
            tenant = Tenant.objects.get(id='ehgymjv')
        except Tenant.DoesNotExist:
            logger.error("Tenant 'ehgymjv' not found in database")
            return Response(
                {
                    "success": False,
                    "error": "Server is misconfigured (tenant lookup failed). Please contact support.",
                    "error_code": "TENANT_NOT_FOUND",
                },
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        submission_ip = request.data.get('submission_ip') or request.META.get('REMOTE_ADDR')
        user_agent = request.data.get('user_agent') or request.META.get('HTTP_USER_AGENT')

        interview_response = InterviewResponse.objects.create(
            phone_no=phone_number,
            candidate_name=candidate_name,
            interview_type=interview_type,
            flow_name='naad_2.0_interview',
            calibration_audio=calibration_url,
            introduction_audio=introduction_url,
            part1_audio=part1_url,
            part2_audio=part2_url,
            status='completed',
            submission_ip=submission_ip,
            user_agent=user_agent,
            tenant=tenant,
        )

        logger.info(
            f"Interview finalized: phone={phone_number}, name={candidate_name}, "
            f"type={interview_type}, id={interview_response.id}"
        )

        # Invalidate dashboard caches (same as legacy submit endpoint).
        from django.core.cache import cache
        tab_key = 'vidushi' if interview_type == 'vidushi' else 'maan_vidushi'
        cache.delete(f"interview_stats_ehgymjv_tab_{tab_key}")
        cache.delete("dashboard_tabs_ehgymjv")

        return Response(
            {
                "success": True,
                "message": "Interview submitted successfully! Thank you for your response.",
                "data": {
                    "id": interview_response.id,
                    "phone_number": interview_response.phone_no,
                    "candidate_name": interview_response.candidate_name,
                    "interview_type": interview_response.interview_type,
                    "timestamp": interview_response.timestamp.isoformat(),
                },
            },
            status=status.HTTP_201_CREATED,
        )

    except Exception as e:
        logger.error(f"Error in public_interview_finalize: {str(e)}", exc_info=True)
        return Response(
            {
                "success": False,
                "error": f"Could not record the interview ({type(e).__name__}). Your audio is safely uploaded — please retry submission.",
                "error_code": "FINALIZE_FAILED",
            },
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )


@api_view(['POST'])
@permission_classes([AllowAny])
def public_employee_audio_upload(request):
    """
    POST /interviews/public/employee-upload/

    Uploads a single Naad 2.0 employee-interview audio clip to our object
    storage (MinIO-backed, served as `azure_storage` for legacy callsite
    compat) and returns the public URL.

    Replaces the previous frontend-direct-to-Azure-with-SAS pattern, which
    (a) baked a long-lived SAS token into the JS bundle — same Platform
    Term 3.b credential-exposure issue we cleaned up in the May 2026
    compliance pass — and (b) is now broken because the original Azure
    Blob storage account `pdffornurenai` has been decommissioned (DNS no
    longer resolves).

    Form data:
        - audio:            the audio file blob (required, multipart)
        - employee_email:   identifier used for the blob key (required)
        - part_name:        'part1' or 'part2' (required)
        - file_extension:   defaults to 'webm' (frontend records as webm)

    Returns:
        201 {
            "success": true,
            "url": "https://storage.nuren.ai/nuren-media/interviews/employee/...",
            "part_name": "part1"
        }
        400 / 500 on validation or upload failure with {"success": false,
        "error": "..."}.
    """
    try:
        from .azure_storage import get_azure_storage_client

        audio_file = request.FILES.get('audio')
        employee_email = (request.data.get('employee_email') or '').strip().lower()
        part_name = (request.data.get('part_name') or '').strip()
        file_extension = (request.data.get('file_extension') or 'webm').lstrip('.').lower()

        if not audio_file:
            return Response(
                {"success": False, "error": "audio file is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not employee_email or '@' not in employee_email:
            return Response(
                {"success": False, "error": "valid employee_email is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if part_name not in ('part1', 'part2'):
            return Response(
                {"success": False, "error": "part_name must be 'part1' or 'part2'"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            storage = get_azure_storage_client()
        except Exception as e:
            logger.error(f"Failed to initialize storage client: {e}")
            return Response(
                {"success": False, "error": "Storage service is not available. Please try again later."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        # `candidate_name` arg drives the per-record folder; we use the
        # email here (sanitised by the storage helper) so per-employee
        # uploads cluster together in MinIO.
        url = storage.upload_audio_file(
            file_data=audio_file,
            candidate_name=employee_email,
            interview_type='employee',
            part_name=part_name,
            file_extension=file_extension,
        )
        if not url:
            return Response(
                {"success": False, "error": "Audio upload failed. Please try again."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        logger.info(
            f"Employee audio uploaded: email={employee_email}, part={part_name}, url={url}"
        )
        return Response(
            {"success": True, "url": url, "part_name": part_name},
            status=status.HTTP_201_CREATED,
        )

    except Exception as e:
        logger.error(f"Error in public employee audio upload: {str(e)}", exc_info=True)
        return Response(
            {"success": False, "error": "An unexpected error occurred. Please try again later."},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )
