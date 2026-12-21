from django.contrib.auth.models import User
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.tokens import default_token_generator
from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils.encoding import force_str
from django.utils.http import urlsafe_base64_decode
from rest_framework import serializers

from .dedup import normalize_label
from .grounding import MAX_NAME_CHARS, clean_identity, source_url_or_empty
from .models import (
    FRAGRANCE_STATUSES,
    MAX_COLLECTION_SIZE,
    Fragrance,
    FragranceConfig,
    FragranceEvaluation,
    Plan,
    PreferenceProfile,
    Recommendation,
    RecommendationRun,
)
from .recipient import delivery_fields
from .search import sanitize_query
from .services import MAX_RUN_DAY_OF_MONTH, MAX_RUN_RETRIES, resolve_beta_invite_signup
from .slugs import has_identity, slugify_house, slugify_name


class RecommendationSerializer(serializers.ModelSerializer):
    rating = serializers.SerializerMethodField()
    run_triggered_at = serializers.DateTimeField(source='run.triggered_at', read_only=True)

    class Meta:
        model = Recommendation
        fields = [
            'id',
            'run',
            'run_triggered_at',
            'name',
            'house',
            'status',
            'rationale',
            'search_source_url',
            'rating',
        ]
        read_only_fields = fields

    def to_representation(self, instance: Recommendation) -> dict:
        # Rows stored before the scheme check may hold a non-http(s) URL.
        data = super().to_representation(instance)
        data['search_source_url'] = source_url_or_empty(url=data.get('search_source_url'))
        return data

    def get_rating(self, obj: Recommendation) -> str | None:
        # promoted_fragrance is a reverse OneToOneField accessor; it raises
        # RelatedObjectDoesNotExist (an AttributeError subclass) on no match,
        # so getattr(..., None) is the correct idiom here, not try/except.
        fragrance = getattr(obj, 'promoted_fragrance', None)
        return fragrance.status if fragrance else None


class BetaAcceptSerializer(serializers.Serializer):
    """
    Validates a beta-invite token and the new password, but does not itself
    mutate anything -- BetaAcceptView performs the actual status transition
    under a row lock, since single-use enforcement needs to happen at the
    point of mutation, not at validation time, to be race-safe against a
    replayed link.

    Token resolution is delegated to services.resolve_beta_invite_signup,
    which raises BetaInviteTokenInvalidError / BetaInviteTokenAlreadyUsedError
    rather than serializers.ValidationError -- those propagate out of
    is_valid() uncaught, and BetaAcceptView translates them into the 400
    "invalid_or_expired" / 409 "already_used" contract. Only the password
    field uses DRF's normal ValidationError shape.
    """

    # allow_blank=True: an empty string must reach resolve_beta_invite_signup
    # and come back as the standard {"code": "invalid_or_expired"} shape,
    # the same as GET's request.query_params.get("token", "") -- without it,
    # DRF's field-level blank check would reject first with a third response
    # shape ({"token": ["This field may not be blank."]}) not in the
    # documented contract. A wholly *missing* "token" key still 400s with
    # that DRF field-required shape; the real frontend form always sends a
    # string (possibly empty), so that case is unreachable in practice.
    token = serializers.CharField(allow_blank=True)
    password = serializers.CharField(write_only=True)

    def validate(self, attrs: dict) -> dict:
        signup = resolve_beta_invite_signup(token=attrs['token'])

        try:
            validate_password(password=attrs['password'], user=signup.invited_user)
        except DjangoValidationError as exc:
            raise serializers.ValidationError({'password': list(exc.messages)})

        attrs['signup_id'] = signup.id
        return attrs


class BetaSignupSerializer(serializers.Serializer):
    email = serializers.EmailField()
    # Honeypot: real users never see or fill this field (hidden in the
    # frontend form); a bot that fills every input trips it. Non-empty means
    # silently drop the submission, never store it.
    website = serializers.CharField(required=False, allow_blank=True, default='')


class ChangePasswordSerializer(serializers.Serializer):
    current_password = serializers.CharField(write_only=True)
    new_password = serializers.CharField(write_only=True)
    new_password_confirm = serializers.CharField(write_only=True)
    refresh = serializers.CharField(write_only=True, required=False, allow_blank=True)

    def validate(self, attrs: dict) -> dict:
        user = self.context['request'].user
        if not user.check_password(attrs['current_password']):
            raise serializers.ValidationError({'current_password': 'Current password is incorrect.'})
        if attrs['new_password'] != attrs['new_password_confirm']:
            raise serializers.ValidationError({'new_password_confirm': 'Passwords do not match.'})
        try:
            validate_password(attrs['new_password'], user)
        except DjangoValidationError as exc:
            raise serializers.ValidationError({'new_password': list(exc.messages)})
        return attrs


class ChangePlanSerializer(serializers.Serializer):
    """Only a plan slug, resolved server-side to a Plan; never a price id."""

    plan = serializers.SlugField()


class CheckoutCreateSerializer(serializers.Serializer):
    """
    Only a plan slug -- an opaque key into the server-owned Plan table.
    A client-supplied price_id is never a recognized field here, so DRF
    silently ignores it rather than accepting it; BillingCheckoutView always
    resolves the Stripe Price id itself via Plan.objects.get(slug=...).
    """

    slug = serializers.SlugField()


class FragranceConfigSerializer(serializers.ModelSerializer):
    """
    `recipient_email` is read-only here and always the verified address; a
    change goes through POST /config/recipient/ (see fragrance/recipient.py).
    The pending block is computed server-side so clients never compare clocks.
    """

    class Meta:
        model = FragranceConfig
        exclude = ['user']
        read_only_fields = ['recipient_email']
        # An out-of-range value would save and then yield an invalid crontab;
        # django-celery-beat swallows that error, silently losing the run.
        # Day of month stops at 28: 29-31 would skip short months.
        extra_kwargs = {
            'run_hour': {'min_value': 0, 'max_value': 23},
            'run_day_of_week': {'min_value': 0, 'max_value': 6},
            'run_day_of_month': {'min_value': 1, 'max_value': MAX_RUN_DAY_OF_MONTH},
            'run_month': {'min_value': 1, 'max_value': 12},
        }

    def update(self, instance: FragranceConfig, validated_data: dict) -> FragranceConfig:
        """
        Writes only the submitted columns. A full save() would write back the
        recipient_email loaded at the start of the request and undo a
        delivery-address confirmation committed in between.
        """
        for name, value in validated_data.items():
            setattr(instance, name, value)
        if validated_data:
            instance.save(update_fields=list(validated_data))
        instance.refresh_from_db(fields=['recipient_email'])
        return instance

    def to_representation(self, instance: FragranceConfig) -> dict:
        data = super().to_representation(instance)
        # The address deliveries actually use: a blank column falls back to the account email.
        data['recipient_email'] = str(instance.recipient_email or instance.user.email or '')
        fields = delivery_fields(user=instance.user)
        for key in ('pending_expires_at', 'resend_available_at'):
            value = fields[key]
            fields[key] = serializers.DateTimeField().to_representation(value=value) if value else None
        data.update(fields)
        return data


class FragranceSerializer(serializers.ModelSerializer):
    class Meta:
        model = Fragrance
        exclude = ['user']
        read_only_fields = ['added_at', 'source_recommendation']

    def validate(self, attrs: dict) -> dict:
        """
        DRF cannot derive a validator from the (user, name_slug, house_slug)
        constraint (user is excluded, slugs are not editable), so identity
        uniqueness is checked here against the same slug rules the model and
        the constraint use. The view still maps a racing IntegrityError to 409.
        """
        user = self.context['request'].user
        instance = self.instance
        name = attrs.get('name', instance.name if instance else '')
        house = attrs.get('house', instance.house if instance else '')

        if instance is None and Fragrance.objects.filter(user=user).count() >= MAX_COLLECTION_SIZE:
            raise serializers.ValidationError(
                f'Your collection is limited to {MAX_COLLECTION_SIZE} fragrances. '
                'Remove some before adding more.'
            )
        name_changed = instance is None or ('name' in attrs and attrs['name'] != instance.name)
        if name_changed and not has_identity(name):
            raise serializers.ValidationError(
                {'name': 'The fragrance name must contain letters or numbers.'}
            )

        name_slug = slugify_name(name)
        house_slug = slugify_house(house)
        if instance is not None and (name_slug, house_slug) == (
            slugify_name(instance.name),
            slugify_house(instance.house),
        ):
            # Unchanged identity (notes-only PATCH, case-only rename, or a
            # disambiguated '-dup<id>' row): nothing new to collide with.
            return attrs
        clash = Fragrance.objects.filter(user=user, name_slug=name_slug, house_slug=house_slug)
        if instance is not None:
            clash = clash.exclude(pk=instance.pk)
        if clash.exists():
            raise serializers.ValidationError(
                {'name': 'A fragrance with this name and house is already in your collection.'}
            )
        return attrs


class PasswordResetConfirmSerializer(serializers.Serializer):
    uid = serializers.CharField()
    token = serializers.CharField()
    new_password = serializers.CharField(write_only=True)
    new_password_confirm = serializers.CharField(write_only=True)

    def validate(self, attrs: dict) -> dict:
        if attrs['new_password'] != attrs['new_password_confirm']:
            raise serializers.ValidationError({'new_password_confirm': 'Passwords do not match.'})
        try:
            pk = force_str(urlsafe_base64_decode(attrs['uid']))
            user = User.objects.get(pk=pk)
        except (User.DoesNotExist, ValueError, TypeError, OverflowError):
            raise serializers.ValidationError('Invalid or expired reset link.')
        if not default_token_generator.check_token(user=user, token=attrs['token']):
            raise serializers.ValidationError('Invalid or expired reset link.')
        try:
            validate_password(password=attrs['new_password'], user=user)
        except DjangoValidationError as exc:
            raise serializers.ValidationError({'new_password': list(exc.messages)})
        attrs['user'] = user
        return attrs


class PasswordResetRequestSerializer(serializers.Serializer):
    email = serializers.EmailField()


class PlanSerializer(serializers.ModelSerializer):
    """
    Deliberately excludes stripe_price_id (and every other internal field):
    the whole point of the slug indirection in CheckoutCreateSerializer is
    that a Stripe Price id never leaves the server, so it must not leak back
    out through the GET that renders the paywall either.
    """

    class Meta:
        model = Plan
        fields = ["slug", "name", "amount_cents", "currency", "billing_interval"]


class PreferenceProfileSerializer(serializers.ModelSerializer):
    class Meta:
        model = PreferenceProfile
        exclude = ['user']
        read_only_fields = ['generated_at']


class RecommendationRatingSerializer(serializers.Serializer):
    action = serializers.ChoiceField(choices=FRAGRANCE_STATUSES)


class RecommendationRunSerializer(serializers.ModelSerializer):
    """
    A run is a whole retry chain (one row). Retry bookkeeping columns are
    excluded and re-exposed as `attempt`, `max_attempts` and `retry`;
    `error_message` is blank unless the requester is staff (strictly
    is_staff, like the subscription payload's is_staff), and blank when there
    is no request to prove otherwise.
    """

    picks = RecommendationSerializer(many=True, read_only=True)
    max_attempts = serializers.SerializerMethodField()
    retry = serializers.SerializerMethodField()

    class Meta:
        model = RecommendationRun
        exclude = [
            'user',
            'attempt_started_at',
            'retry_state',
            'next_retry_at',
            'last_failed_at',
            'retry_notice_sent_at',
            'exhausted_notice_sent_at',
            'operator_notified_at',
        ]
        read_only_fields = ['triggered_at', 'status', 'email_status', 'celery_task_id', 'error_message', 'sent_at', 'attempt']

    def get_max_attempts(self, obj: RecommendationRun) -> int:
        return MAX_RUN_RETRIES + 1

    def get_retry(self, obj: RecommendationRun) -> dict | None:
        if obj.status != 'failed' or not obj.retry_state:
            return None
        return {
            'state': obj.retry_state,
            'retries_remaining': (
                0 if obj.retry_state == 'exhausted' else max(0, MAX_RUN_RETRIES - (obj.attempt - 1))
            ),
            'next_retry_at': (
                serializers.DateTimeField().to_representation(value=obj.next_retry_at)
                if obj.retry_state == 'scheduled' and obj.next_retry_at
                else None
            ),
            'last_failed_at': (
                serializers.DateTimeField().to_representation(value=obj.last_failed_at)
                if obj.last_failed_at
                else None
            ),
        }

    def to_representation(self, instance: RecommendationRun) -> dict:
        data = super().to_representation(instance=instance)
        request = self.context.get('request')
        if not (request is not None and request.user.is_staff):
            data['error_message'] = ''
        return data


EVALUATION_FAILED_DETAIL = "The evaluation could not be completed. Please try again."


class FragranceEvaluationSerializer(serializers.ModelSerializer):
    """
    Read-only. `error_message` is a fixed sentence for the owner of a failed row, and the
    recorded (sanitized) text only for staff, as with RecommendationRunSerializer. `would_enjoy`
    is null until a verdict exists. `profile_missing` is true when the verdict was reached from
    the collection alone. `collection_match` names the Fragrance behind `already_in_collection`.
    """

    would_enjoy = serializers.SerializerMethodField()
    error_message = serializers.SerializerMethodField()
    collection_match = serializers.SerializerMethodField()

    class Meta:
        model = FragranceEvaluation
        fields = [
            'id',
            'query',
            'status',
            'candidates',
            'name',
            'house',
            'source_url',
            'description_grounded',
            'would_enjoy',
            'enjoy_reasoning',
            'summary',
            'is_duplicative',
            'duplicates',
            'already_in_collection',
            'collection_match',
            'previously_recommended',
            'profile_missing',
            'error_message',
            'created_at',
        ]
        read_only_fields = fields

    def get_would_enjoy(self, obj: FragranceEvaluation) -> str | None:
        return obj.would_enjoy or None

    def get_error_message(self, obj: FragranceEvaluation) -> str:
        if obj.status != 'failed':
            return ''
        request = self.context.get('request')
        if request is not None and getattr(request.user, 'is_staff', False):
            return obj.error_message
        return EVALUATION_FAILED_DETAIL

    def get_collection_match(self, obj: FragranceEvaluation) -> dict | None:
        match = obj.collection_match
        if match is None:
            return None
        return {'fragrance_id': match.id, 'name': match.name, 'house': match.house}


class EvaluationCreateSerializer(serializers.Serializer):
    MAX_QUERY_CHARS = 200

    query = serializers.CharField(min_length=2, max_length=MAX_QUERY_CHARS)

    def validate_query(self, value: str) -> str:
        cleaned = normalize_label(value, max_chars=self.MAX_QUERY_CHARS)
        # What is searched is the sanitized form: a query made only of search-engine
        # commands ("!g", ":fr") has nothing left to look up.
        if len(sanitize_query(query=cleaned)) < 2:
            raise serializers.ValidationError("Enter the name of a fragrance.")
        return cleaned


class EvaluationManualEntrySerializer(serializers.Serializer):
    name = serializers.CharField(max_length=MAX_NAME_CHARS)
    house = serializers.CharField(max_length=MAX_NAME_CHARS, required=False, allow_blank=True, default="")

    def validate(self, attrs: dict) -> dict:
        name, house, problem = clean_identity(name=attrs["name"], house=attrs.get("house", ""))
        if problem is not None:
            raise serializers.ValidationError({"name": ["Enter a plain fragrance name and house."]})
        return {"name": name, "house": house}


class EvaluationConfirmSerializer(serializers.Serializer):
    """Exactly one of candidate_index (an option from the lookup) or manual {name, house}."""

    candidate_index = serializers.IntegerField(required=False, min_value=0)
    manual = EvaluationManualEntrySerializer(required=False)

    def validate(self, attrs: dict) -> dict:
        if ("candidate_index" in attrs) == ("manual" in attrs):
            raise serializers.ValidationError("Send either candidate_index or manual.")
        return attrs
class SearchRecommendationSerializer(serializers.ModelSerializer):
    run_triggered_at = serializers.DateTimeField(source='run.triggered_at', read_only=True)

    class Meta:
        model = Recommendation
        fields = ['id', 'run', 'run_triggered_at', 'name', 'house', 'status']
        read_only_fields = fields


class SearchCollectionSerializer(serializers.ModelSerializer):
    """Typeahead payload: deliberately omits `notes`."""

    class Meta:
        model = Fragrance
        fields = ['id', 'name', 'house', 'status']
        read_only_fields = fields
