"""
fragrance/tasks.py

Implements Celery tasks for Fragrance Recommendation Runs
"""

from celery import shared_task
from django.conf import settings
from django.core.mail import EmailMessage
from django.db.models import Max
from django.template.loader import render_to_string
from django.utils import timezone

from .ai_providers import registry
from .ai_providers.base import StructuredLLMProvider, sanitize_sdk_error_message
from .ai_providers.registry import (
    EnumEnforcementUnsupportedError,
    MissingCredentialError,
    NoActiveAIModelConfigError,
)
from .candidate_pool import InsufficientCandidatesError, build_candidate_pool
from .deadline import (
    DeadlineProvider,
    check_deadline,
    clear_deadline,
    deadline_passed,
    start_deadline,
)
from .llm import (
    DedupExhaustedError,
    extract_fragrances,
    generate_email_content,
    generate_preference_profile,
    select_candidates,
)
from .models import Fragrance, FragranceConfig, PreferenceProfile, RecommendationRun
from .search import run_discovery_searches, verify_candidates
from .services import generate_recommendation_token

RATING_ACTIONS = ('own', 'like', 'dislike')

RUN_TIMEOUT_MESSAGE = "Run took too long and was stopped."

# Configuration errors: retrying on the same backoff as transient
# network/API errors cannot fix a missing AIModelConfig row, a missing API
# key, or an active model that can't grammar-enforce enum — so these fail
# the run on the first attempt instead of after 2 retries x 300s (up to 10
# minutes of a config error being invisible in run.error_message).
NON_RETRYABLE_CONFIG_EXCEPTIONS = (
    NoActiveAIModelConfigError,
    MissingCredentialError,
    EnumEnforcementUnsupportedError,
)
# Beyond config errors: dedup exhaustion, and a pool left too small by the
# user's known fragrances, follow from DB state a retry 300 s later does not
# change, so the retries would mostly repeat the spend.
NON_RETRYABLE_EXCEPTIONS = (
    *NON_RETRYABLE_CONFIG_EXCEPTIONS,
    DedupExhaustedError,
    InsufficientCandidatesError,
)


def render_and_send_email(user_id: int, run_id: int) -> None:
    """Pipeline step 6. Renders the email HTML and sends via the centralized sender."""
    run = (
        RecommendationRun.objects
        .select_related('profile')
        .prefetch_related('picks')
        .get(id=run_id)
    )
    config = FragranceConfig.objects.get(user_id=user_id)

    # Attach ad-hoc confirm_url_* attributes directly onto the prefetched pick instances
    # so the template can reference pick.confirm_url_own/_like/_dislike without a second
    # query or a parallel context structure. Only 'confirmed' picks are rated from the
    # email — 'replaced' picks are never shown, so they get no tokens.
    for pick in run.picks.all():
        if pick.status != 'confirmed':
            continue
        for rating_action in RATING_ACTIONS:
            token = generate_recommendation_token(recommendation=pick, action=rating_action)
            setattr(
                pick,
                f'confirm_url_{rating_action}',
                f'{settings.FRONTEND_URL}/recommendations/confirm?t={token}',
            )

    html = render_to_string(
        template_name='fragrance/recommendation_email.html',
        context={'run': run},
    )
    run.email_html = html
    run.save(update_fields=['email_html'])

    email = EmailMessage(
        subject=f'Fragrance Picks — {run.triggered_at.strftime("%B %Y")}',
        body=html,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[config.recipient_email],
    )
    email.content_subtype = 'html'
    email.send()

    run.sent_at = timezone.now()
    run.email_status = 'sent'
    run.save(update_fields=['sent_at', 'email_status'])


def _resolve_profile(
    user_id: int, run_id: int, provider: StructuredLLMProvider
) -> PreferenceProfile:
    """
    Return the profile to use for this run. Generates a new one via LLM only when the
    user's fragrance collection has changed since the last profile was produced; otherwise
    reuses the latest existing profile to avoid an unnecessary LLM call.
    """
    latest_change = (
        Fragrance.objects
        .filter(user_id=user_id)
        .aggregate(Max('updated_at'))['updated_at__max']
    )
    latest_profile = (
        PreferenceProfile.objects
        .filter(user_id=user_id)
        .order_by('-generated_at')
        .first()
    )

    needs_new_profile = (
        latest_profile is None
        or latest_change is None
        or latest_change > latest_profile.generated_at
    )

    if needs_new_profile:
        return generate_preference_profile(
            user_id=user_id, run_id=run_id, provider=provider
        )

    # Reuse the existing profile but still link it to this run.
    RecommendationRun.objects.filter(id=run_id).update(profile=latest_profile)
    return latest_profile


@shared_task(bind=True, max_retries=5)
def send_recommendation_email(self: 'send_recommendation_email', user_id: int, run_id: int) -> None:
    """Sends the recommendation email for a completed run. Retried independently of generation."""
    try:
        render_and_send_email(user_id=user_id, run_id=run_id)
    except Exception as exc:
        if self.request.retries >= self.max_retries:
            RecommendationRun.objects.filter(id=run_id).update(
                email_status='failed',
                error_message=f"Email delivery failed after {self.max_retries} retries: {exc}",
            )
            raise
        raise self.retry(exc=exc, countdown=300)


@shared_task(bind=True, max_retries=2)
def monthly_fragrance_run(self: 'monthly_fragrance_run', user_id: int, run_id: int | None = None) -> None:
    from .models import Recommendation
    if run_id is None:
        run = RecommendationRun.objects.create(user_id=user_id, status='running')
    else:
        run = RecommendationRun.objects.get(id=run_id, user_id=user_id)
        run.status = 'running'
        run.error_message = ''
        run.save(update_fields=['status', 'error_message'])
        # Wipe any picks from a previous attempt so retries start clean.
        Recommendation.objects.filter(user_id=user_id, run=run).delete()
    # The Anthropic and OpenAI SDKs retry on any Exception, so an exception
    # injected from outside (a Celery soft limit) can be absorbed inside a call;
    # this monotonic deadline, checked between steps and before every model and
    # search call, is what actually stops an over-long attempt.
    start_deadline()
    try:
        # Resolved once per run, not once per call: a run must not straddle two
        # providers if an admin flips AIModelConfig.is_active mid-run. Resolved
        # inside this try so a misconfigured/unverified active model (no active
        # row, missing API key, or a model that can't grammar-enforce enum for
        # the email-content call) lands in run.error_message via the except
        # block below, instead of raising before the run row is even 'running'.
        config = registry.get_active_config(enum_required=True)
        provider = DeadlineProvider(provider=registry.build_provider(config=config))
        run.provider_family = config.family
        run.provider_model_id = config.model_id
        run.save(update_fields=['provider_family', 'provider_model_id'])

        check_deadline()
        profile = _resolve_profile(user_id=user_id, run_id=run.id, provider=provider)
        check_deadline()
        results = run_discovery_searches(user_id=user_id, profile_id=profile.id)
        check_deadline()
        entries = extract_fragrances(search_results=results, provider=provider)
        check_deadline()
        pool = build_candidate_pool(user_id=user_id, entries=entries, search_results=results)
        candidates, backups = select_candidates(
            user_id=user_id,
            profile_id=profile.id,
            pool=pool,
            provider=provider,
        )
        check_deadline()
        picks = verify_candidates(
            user_id=user_id,
            run_id=run.id,
            candidates=candidates,
            profile=profile,
            provider=provider,
            backups=backups,
        )
        check_deadline()
        generate_email_content(run_id=run.id, verified_picks=picks, provider=provider)
        check_deadline()
        run.status = 'done'
        run.email_status = 'pending'
        run.save(update_fields=['status', 'email_status'])
        send_recommendation_email.delay(user_id=user_id, run_id=run.id)
    except Exception as exc:
        # Config errors, dedup exhaustion and a too-small pool fail immediately,
        # on any attempt — retrying can't fix them. Everything else keeps the existing
        # retry-then-fail behavior.
        # Either way, the message that lands in run.error_message (served to
        # the frontend via the authenticated /runs/ API) is sanitized: a raw
        # str(exc) on an OpenAI/Anthropic SDK APIError can otherwise carry a
        # vendor-masked key fragment.
        is_config_error = isinstance(exc, NON_RETRYABLE_EXCEPTIONS)
        is_final_attempt = self.request.retries >= self.max_retries
        if is_config_error or is_final_attempt:
            run.status = 'failed'
            # An error after the deadline is the overrun surfacing (the SDK gave
            # up, or the check raised), so it is recorded as the timeout.
            run.error_message = RUN_TIMEOUT_MESSAGE if deadline_passed() else sanitize_sdk_error_message(exc)
            run.save(update_fields=['status', 'error_message'])
            raise
        # Scheduled runs arrive without run_id; passing it makes the retry reuse
        # this row (and wipe its picks) instead of creating another. args=[]
        # replaces the original positional user_id.
        raise self.retry(
            exc=exc,
            countdown=300,
            args=[],
            kwargs={'user_id': user_id, 'run_id': run.id},
        )
    finally:
        clear_deadline()
