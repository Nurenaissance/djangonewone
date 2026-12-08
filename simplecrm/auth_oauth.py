import jwt
import datetime
import json

from django.http import JsonResponse
from django.contrib.auth import authenticate
from django.conf import settings
from django.views.decorators.csrf import csrf_exempt

from tenant.models import Tenant


@csrf_exempt
def oauth_token(request):
    if request.method != "POST":
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    try:
        body = json.loads(request.body.decode("utf-8"))
    except Exception:
        return JsonResponse({"error": "invalid_json"}, status=400)

    grant_type = body.get("grant_type")

    # ==================================================
    # LOGIN FLOW
    # ==================================================
    if grant_type == "password":
        user = authenticate(
            username=body.get("username"),
            password=body.get("password"),
        )

        if not user:
            return JsonResponse({"error": "invalid_credentials"}, status=401)

        tenant_id = getattr(user, "tenant_id", None)
        role = getattr(user, "role", None)

        # Fetch tenant tier
        try:
            tenant_obj = Tenant.objects.get(id=tenant_id)
            tier = tenant_obj.tier
        except Tenant.DoesNotExist:
            tier = "free"

        now = datetime.datetime.utcnow()

        access_payload = {
            "sub": str(user.id),
            "tenant_id": str(tenant_id),
            "tier": tier,
            "role": role,
            "scope": "user",
            "iat": now,
            "exp": now + datetime.timedelta(seconds=settings.JWT_ACCESS_TOKEN_LIFETIME),
        }

        refresh_payload = {
            "sub": str(user.id),
            "tenant_id": str(tenant_id),
            "tier": tier,
            "role": role,
            "type": "refresh",
            "iat": now,
            "exp": now + datetime.timedelta(seconds=settings.JWT_REFRESH_TOKEN_LIFETIME),
        }

        return JsonResponse({
            "access_token": jwt.encode(
                access_payload,
                settings.JWT_SECRET,
                algorithm=settings.JWT_ALGORITHM,
            ),
            "refresh_token": jwt.encode(
                refresh_payload,
                settings.JWT_SECRET,
                algorithm=settings.JWT_ALGORITHM,
            ),
            "token_type": "Bearer",
            "expires_in": settings.JWT_ACCESS_TOKEN_LIFETIME,

            # ✅ This makes frontend happy
            "user": {
                "id": user.id,
                "tenant_id": tenant_id,
                "tier": tier,
                "role": role,
            }
        })

    # ==================================================
    # REFRESH TOKEN FLOW
    # ==================================================
    if grant_type == "refresh_token":
        refresh_token = body.get("refresh_token")

        if not refresh_token:
            return JsonResponse({"error": "refresh_token_required"}, status=400)

        try:
            payload = jwt.decode(
                refresh_token,
                settings.JWT_SECRET,
                algorithms=[settings.JWT_ALGORITHM],
            )
        except jwt.ExpiredSignatureError:
            return JsonResponse({"error": "refresh_token_expired"}, status=401)
        except jwt.InvalidTokenError:
            return JsonResponse({"error": "invalid_refresh_token"}, status=401)

        now = datetime.datetime.utcnow()

        access_payload = {
            "sub": payload["sub"],
            "tenant_id": payload["tenant_id"],
            "tier": payload.get("tier", "free"),
            "role": payload.get("role"),
            "scope": "user",
            "iat": now,
            "exp": now + datetime.timedelta(seconds=settings.JWT_ACCESS_TOKEN_LIFETIME),
        }

        return JsonResponse({
            "access_token": jwt.encode(
                access_payload,
                settings.JWT_SECRET,
                algorithm=settings.JWT_ALGORITHM,
            ),
            "token_type": "Bearer",
            "expires_in": settings.JWT_ACCESS_TOKEN_LIFETIME,
        })

    return JsonResponse({"error": "unsupported_grant_type"}, status=400)


# Service-bearer lifetime: short enough that a stolen service token expires
# fast, long enough that the frontend doesn't roundtrip on every API call.
SERVICE_TOKEN_LIFETIME_SECONDS = 300  # 5 minutes


@csrf_exempt
def exchange_token(request):
    """Mint a short-lived service JWT for the authenticated caller.

    The frontend calls this with its long-lived access JWT in the Authorization
    header (handled by JWTAuthMiddleware, which sets request.user_id and
    request.tenant_id). We re-mint a token with a "service" scope and a much
    shorter expiry so the credential that traverses FastAPI/Node has a tight
    blast radius.
    """
    if request.method != "POST":
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    user_id = getattr(request, "user_id", None)
    tenant_id = getattr(request, "tenant_id", None)
    if not user_id:
        # JWTAuthMiddleware would normally 401 before we get here; this branch
        # only fires if something is misconfigured. Be explicit anyway.
        return JsonResponse({"error": "unauthorized"}, status=401)

    now = datetime.datetime.utcnow()
    payload = {
        "sub": str(user_id),
        "tenant_id": str(tenant_id) if tenant_id else None,
        "scope": "service",
        "iat": now,
        "exp": now + datetime.timedelta(seconds=SERVICE_TOKEN_LIFETIME_SECONDS),
    }

    return JsonResponse({
        "token": jwt.encode(payload, settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM),
        "expires_in": SERVICE_TOKEN_LIFETIME_SECONDS,
        "token_type": "Bearer",
    })
