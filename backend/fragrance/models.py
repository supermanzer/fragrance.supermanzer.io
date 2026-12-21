from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import IntegrityError, models, transaction
from django.utils import timezone

from .slugs import is_disambiguated_slug, slugify_house, slugify_name


# Constants
# Per-user cap on Fragrance rows (API create + CSV import). Every pipeline
# prompt scales with the collection, so this bounds per-run LLM cost.
MAX_COLLECTION_SIZE = 500
AI_PROVIDER_FAMILIES = [
    ("anthropic", "Anthropic"),
    ("openai", "OpenAI"),
    ("qwen", "Qwen"),
]


# Anthropic models whose Messages API returns 400 invalid_request_error for a
# forced tool_choice (type "tool" or "any"). Matched as model-id prefixes so a
# dated snapshot id is covered too. A row for one of these always uses the
# structured-output request mode (see AIModelConfig.uses_structured_output_format)
# whatever its requires_structured_output_format flag says. Models that accept
# forced tool_choice (Haiku 5.5, Sonnet 5, Opus 5, Opus 4.x, ...) are
# deliberately absent. A newly released model that rejects it must be added
# here or have its row's flag set. Matched on a "-" boundary (see
# AIModelConfig.uses_structured_output_format).
FORCED_TOOL_CHOICE_REJECTING_MODEL_PREFIXES = (
    "claude-opus-5-5",
    "claude-sonnet-5-5",
    "claude-fable-5-2",
    "claude-mythos-5-2",
    "claude-fable-5-1",
    "claude-mythos-5-1",
)


BETA_SIGNUP_STATUSES = [
    ("pending", "Pending"),
    ("approved", "Approved"),
    ("converted", "Converted"),
    ("rejected", "Rejected"),
]


BILLING_INTERVALS = [
    ("month", "Month"),
    ("year", "Year"),
]


EVALUATION_STATUSES = [
    ("looking_up", "Looking up"),
    ("awaiting_confirmation", "Awaiting confirmation"),
    ("evaluating", "Evaluating"),
    ("done", "Done"),
    ("failed", "Failed"),
]


EVALUATION_VERDICTS = [
    ("likely", "Likely"),
    ("maybe", "Maybe"),
    ("unlikely", "Unlikely"),
]


EMAIL_STATUSES = [
    ("pending", "Pending"),
    ("sent", "Sent"),
    ("failed", "Failed"),
]


FRAGRANCE_STATUSES = [
    ("own", "Own"),
    ("like", "Like"),
    ("dislike", "Don't Like"),
]


# Only monthly is offered for now; weekly/yearly may return, so the
# run_day_of_week/run_month columns and signals.py's branches stay.
FREQUENCIES = [
    ("monthly", "Monthly"),
]


PAYMENT_RECOVERY_STATES = [
    ("retrying", "Retrying"),
    ("failed", "Failed"),
]


LAPSE_REASONS = [
    ("payment_failed", "Payment failed"),
    ("cancelled", "Cancelled"),
]


PICK_STATUSES = [("confirmed", "Confirmed"), ("replaced", "Replaced")]


# A failed run's retry chain. "" is a run that is not in a chain (never
# failed, or failed before retries existed, or never queued).
RUN_RETRY_STATES = [
    ("scheduled", "Scheduled"),
    ("exhausted", "Exhausted"),
    ("stopped", "Stopped"),
]


RECIPIENT_PURPOSES = [
    ("delivery", "Delivery"),
    ("receipt", "Receipt"),
]


RUN_STATUSES = [
    ("pending", "Pending"),
    ("running", "Running"),
    ("done", "Done"),
    ("failed", "Failed"),
]


STRIPE_EVENT_STATUSES = [
    ("received", "Received"),
    ("processed", "Processed"),
    ("failed", "Failed"),
]


SUBSCRIPTION_STATUSES = [
    ("none", "None"),
    ("checkout_started", "Checkout Started"),
    ("active", "Active"),
    ("revoked", "Revoked"),
]


class ActiveAIModelConfigConflictError(Exception):
    """
    Raised when two concurrent saves both try to make a different
    AIModelConfig row the active one. The DB-level partial unique index
    (`one_active_ai_model_config`) is the actual source of truth — this
    exists to translate the resulting IntegrityError into a message an admin
    can act on, since the raw constraint-violation text names an index, not
    a row.
    """


class Plan(models.Model):
    """
    Billing terms and usage terms, deliberately separate. `billing_interval`
    describes how the customer is charged (how long access lasts is dated
    only by Stripe's own invoice period, never by a field here);
    `quota_period_days` and `max_runs_per_quota_period` describe how often
    the pipeline may run. They must stay separate fields: a single period
    reused for both would let an annual subscriber take twelve runs on the
    first of January. The quota chokepoint (a later slice) reads
    `quota_period_days` on every plan and must never look at
    `billing_interval`.

    Plans are created by hand in Django admin. `stripe_price_id` is editable
    only on the add form: a changed price id would silently stop every
    current subscriber's renewals from matching (billing._match_plan_line),
    so a new Price means a NEW Plan row.
    """

    name = models.CharField(max_length=100)
    slug = models.SlugField(unique=True)
    stripe_price_id = models.CharField(max_length=255, unique=True)
    amount_cents = models.PositiveIntegerField()
    currency = models.CharField(max_length=3, default="usd")
    billing_interval = models.CharField(max_length=5, choices=BILLING_INTERVALS)
    quota_period_days = models.PositiveIntegerField(default=30)
    max_runs_per_quota_period = models.PositiveIntegerField(default=1)
    failed_run_grace = models.PositiveIntegerField(default=1)
    # "Offered at checkout / plan-change target" -- never "honoured at
    # renewal". billing._match_plan_line matches ANY Plan row regardless of
    # this flag, on purpose: a retired row (is_active switched off in admin)
    # must keep granting for subscribers still billing on its Price even
    # after it stops being offered here.
    is_active = models.BooleanField(default=True)

    def __str__(self) -> str:
        return f"{self.name} ({self.slug})"


class PreferenceProfile(models.Model):
    """
    LLM-generated tase profile, stored per run so users can see how their profile has evovled over time
    """

    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="preference_profiles"
    )
    generated_at = models.DateTimeField(auto_now_add=True)
    loved_notes = models.TextField()
    liked_notes = models.TextField()
    disliked_notes = models.TextField()
    owns_list = models.JSONField(default=list)
    search_angle_1 = models.CharField(max_length=500)
    search_angle_2 = models.CharField(max_length=500)


class PriceChangeNotice(models.Model):
    """
    Record of one 30-day price-change notice sent to a Plan's subscribers.
    It never touches Stripe or `Plan.amount_cents`: the operator creates the
    new Price/Plan separately, this only tells subscribers what is coming.
    The unique constraint is what makes a second send of the same notice
    impossible, however many admins submit it. `current_amount_cents` is the
    Plan's price at send time, frozen so the record stays true after the
    Plan is edited. `sent_at` is when the emails were queued.
    """

    plan = models.ForeignKey(
        Plan, on_delete=models.PROTECT, related_name="price_change_notices"
    )
    current_amount_cents = models.PositiveIntegerField(editable=False)
    new_amount_cents = models.PositiveIntegerField(
        help_text="New price in the smallest currency unit (cents), in the plan's currency."
    )
    effective_date = models.DateField(
        help_text="First day the new price applies. Must be at least 30 days from today."
    )
    sent_at = models.DateTimeField(null=True, blank=True, editable=False)
    recipient_count = models.PositiveIntegerField(default=0, editable=False)
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        editable=False,
        related_name="price_change_notices",
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["plan", "new_amount_cents", "effective_date"],
                name="unique_price_change_notice",
                violation_error_message=(
                    "A notice for this plan, price and effective date has already been sent."
                ),
            ),
        ]

    def __str__(self) -> str:
        return f"{self.plan.slug}: {self.new_amount_cents} effective {self.effective_date}"


class RecommendationRun(models.Model):
    """
    Executed recommendation generation event. One row per retry chain: a
    failed attempt is retried on this same row (status failed -> pending ->
    running -> done), so `triggered_at` is the chain start and the anchor of
    the quota period, while `attempt_started_at` is the clock of the attempt
    now in flight.
    """

    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="recommendation_runs"
    )
    triggered_at = models.DateTimeField(auto_now_add=True)
    profile = models.ForeignKey(
        PreferenceProfile, on_delete=models.SET_NULL, null=True
    )
    email_html = models.TextField(blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(
        max_length=10, choices=RUN_STATUSES, default="pending"
    )
    celery_task_id = models.CharField(max_length=255, blank=True)
    error_message = models.TextField(blank=True)
    intro = models.TextField(blank=True)  # LLM-generated personalized intro for the email
    email_status = models.CharField(
        max_length=10, choices=EMAIL_STATUSES, null=True, blank=True, default=None
    )
    # Snapshot of the AIModelConfig resolved at run start — plain fields, not a
    # FK, so a run's provenance survives even if the AIModelConfig row it was
    # resolved from is later edited or deleted.
    provider_family = models.CharField(
        max_length=20, choices=AI_PROVIDER_FAMILIES, blank=True
    )
    provider_model_id = models.CharField(max_length=255, blank=True)
    # Retry chain (see services.record_run_failure / claim_run_retry).
    # `attempt` is the number of the most recent attempt started, 1-based.
    # db_default on the NOT NULL columns lets code from before this schema
    # (which never names them) keep inserting during a migrate-first deploy.
    attempt = models.PositiveSmallIntegerField(default=1, db_default=1)
    attempt_started_at = models.DateTimeField(null=True, blank=True)
    retry_state = models.CharField(
        max_length=10, choices=RUN_RETRY_STATES, blank=True, default="", db_default=""
    )
    next_retry_at = models.DateTimeField(null=True, blank=True)
    last_failed_at = models.DateTimeField(null=True, blank=True)
    # Sent-at markers: each notification goes out once per chain, however
    # many times the task that sends it is queued or replayed.
    retry_notice_sent_at = models.DateTimeField(null=True, blank=True)
    exhausted_notice_sent_at = models.DateTimeField(null=True, blank=True)
    operator_notified_at = models.DateTimeField(null=True, blank=True)


class Subscription(models.Model):
    """
    The authorization record -- one per User. Access is granted only by
    `has_active_access`, a timestamp check, never a boolean: nothing needs to
    handle cancellation, because a cancelled subscription simply stops
    producing payments and the window expires on its own.

    The status set is deliberately small: there is no `past_due`,
    `trialing`, or `canceled` to mirror -- Stripe owns those. `revoked`
    exists solely for disputes, the one case where access must end before
    `access_expires_at`.
    """

    user = models.OneToOneField(
        User, on_delete=models.CASCADE, related_name="subscription"
    )
    plan = models.ForeignKey(
        Plan, on_delete=models.SET_NULL, null=True, blank=True, related_name="subscriptions"
    )
    stripe_customer_id = models.CharField(max_length=255, unique=True, null=True, blank=True)
    stripe_subscription_id = models.CharField(max_length=255, unique=True, null=True, blank=True)
    status = models.CharField(max_length=20, choices=SUBSCRIPTION_STATUSES, default="none")
    access_expires_at = models.DateTimeField(null=True, blank=True)
    last_paid_at = models.DateTimeField(null=True, blank=True)
    last_checkout_session_id = models.CharField(max_length=255, blank=True)
    # Outcome of the last retry WE started by paying an open past_due invoice
    # with a newly attached payment method (billing.recover_past_due_invoice).
    # Not derivable from anything else stored locally, and not fetchable from
    # Stripe inside the polled GET /billing/subscription/. Read only through
    # billing.payment_recovery_payload, which hides it once a later payment
    # has been recorded (last_paid_at).
    payment_recovery_state = models.CharField(
        max_length=10, choices=PAYMENT_RECOVERY_STATES, blank=True, default="", db_default=""
    )
    payment_recovery_attempted_at = models.DateTimeField(null=True, blank=True)
    # Why the customer's Stripe subscription stopped renewing, as last observed
    # from Stripe by billing.record_subscription_lapse_signal (blank = unknown
    # or healthy). Advisory only: it never grants or removes access and is
    # surfaced as `lapse_reason` solely while the account is lapsed, and only
    # if no payment has been recorded since lapse_signal_at (the moment of
    # that observation) -- see billing.lapse_reason_payload.
    lapse_reason = models.CharField(
        max_length=20, choices=LAPSE_REASONS, blank=True, default="", db_default=""
    )
    lapse_signal_at = models.DateTimeField(null=True, blank=True)
    # Cached copy of the Stripe Customer's email: the address receipts and
    # invoices go to. Blank = not known locally yet (filled lazily by the
    # first receipt-email read, or at customer creation). Changed only by a
    # confirmed receipt-address change (recipient.confirm_change), never by a
    # webhook and never from or to User.email. db_default keeps code from
    # before this column inserting during a migrate-first deploy.
    receipt_email = models.EmailField(blank=True, default="", db_default="")
    # Last time the lazy fill asked Stripe for the email (whatever the
    # outcome): while the cache is blank, Stripe is not asked again within
    # recipient.RECEIPT_EMAIL_RECHECK_INTERVAL.
    receipt_email_checked_at = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        return f"{self.user} ({self.status})"

    @property
    def has_active_access(self) -> bool:
        if self.access_expires_at is None:
            return False
        return self.status == "active" and self.access_expires_at > timezone.now()


class AIModelConfig(models.Model):
    """
    Selectable (family, model_id) pair for the LLM pipeline, plus its proven
    structured-output capabilities. Holds selection only — never credentials;
    API keys stay in environment variables per family (see fragrance/ai_providers).

    Global configuration, not per-user: unlike every other model in this file,
    there is deliberately no `user` FK here. Which LLM the whole pipeline runs
    against is an operator/admin decision, not a per-tenant one.
    """

    family = models.CharField(max_length=20, choices=AI_PROVIDER_FAMILIES)
    model_id = models.CharField(max_length=255)
    max_tokens_default = models.PositiveIntegerField(default=1024)
    supports_strict_schema = models.BooleanField(default=False)
    supports_enum_enforcement = models.BooleanField(default=False)
    # Anthropic only. True selects the output_config.format request mode instead
    # of a forced tool_choice, for models whose API rejects forced tool use. See
    # uses_structured_output_format for the effective value, which also turns on
    # for model ids in FORCED_TOOL_CHOICE_REJECTING_MODEL_PREFIXES.
    requires_structured_output_format = models.BooleanField(
        default=False,
        db_default=False,
        help_text=(
            "Anthropic only. Use output_config.format instead of a forced tool_choice. "
            "Not for Haiku 4.5, which does not support the effort parameter this mode sends."
        ),
    )
    is_active = models.BooleanField(default=False)
    verified_at = models.DateTimeField(
        null=True, blank=True
    )  # set by the verify_ai_model conformance harness
    # The request mode the conformance run that earned verified_at used; the
    # activation guard requires it to match the row's current mode.
    verified_structured_output_format = models.BooleanField(
        null=True, blank=True, editable=False
    )
    notes = models.TextField(blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["family", "model_id"], name="unique_ai_model_config"
            ),
            # "At most one active row" enforced at the DB level, independent
            # of any transaction's stale snapshot. save() below only reduces
            # how often two admins actually collide with this constraint; it
            # cannot substitute for it — two transactions activating two
            # *different*, already-existing rows near-simultaneously never
            # contend for the same row lock, so app-level checks alone can't
            # serialize them (traced in .claude/reports/
            # 2026-08-30-ai-provider-abstraction-review.md, finding 5).
            models.UniqueConstraint(
                fields=["is_active"],
                condition=models.Q(is_active=True),
                name="one_active_ai_model_config",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.family}:{self.model_id}" + (" (active)" if self.is_active else "")

    @property
    def uses_structured_output_format(self) -> bool:
        """
        The request mode the Anthropic adapter must use for this row: True for
        output_config.format, False for the forced tool_choice. Flag OR known
        rejecting model id, so forgetting the flag on a 5.5 row cannot send a
        request the API will 400.
        """
        if self.family != "anthropic":
            return False
        return self.requires_structured_output_format or any(
            self.model_id == prefix or self.model_id.startswith(f"{prefix}-")
            for prefix in FORCED_TOOL_CHOICE_REJECTING_MODEL_PREFIXES
        )

    def activation_problem(self) -> str | None:
        """
        Why this row may not be active, or None. A row in the structured-output
        mode must carry a verified_at stamped by the conformance harness in that
        same mode, and the stamp must still describe the row: it does not if
        family, model_id or the mode flag changed since the stored row was saved,
        because the harness verified a different request. The guard governs
        becoming active or changing what an active row sends; re-saving a row
        that is already active with the same request shape passes, so
        verification can still repair it (a failed run must be able to reset its
        capability flags). Rows in forced-tool mode are unaffected (the seeded
        default row is active with verified_at null).
        """
        if not self.is_active or not self.uses_structured_output_format:
            return None
        message = (
            f"{self.family}:{self.model_id} uses the structured-output request "
            "mode and cannot be activated until the conformance check has passed "
            "for it. Save it inactive, run 'Run conformance check now' (or "
            "manage.py verify_ai_model), then activate it."
        )
        stored = None
        if self.pk is not None:
            stored = (
                AIModelConfig.objects.filter(pk=self.pk)
                .values("family", "model_id", "requires_structured_output_format", "is_active")
                .first()
            )
        same_request_shape = stored is not None and (
            stored["family"] == self.family
            and stored["model_id"] == self.model_id
            and stored["requires_structured_output_format"]
            == self.requires_structured_output_format
        )
        if same_request_shape and stored["is_active"]:
            return None
        if (
            self.verified_at is None
            or self.verified_structured_output_format is not True
            or (stored is not None and not same_request_shape)
        ):
            return message
        return None

    def clean(self) -> None:
        super().clean()
        problem = self.activation_problem()
        if problem is not None:
            raise ValidationError({"is_active": problem})

    def save(self, *args: object, **kwargs: object) -> None:
        problem = self.activation_problem()
        if problem is not None:
            raise ValidationError({"is_active": problem})
        # Deactivate other rows *before* activating self — the reverse of
        # this method's original order — so this transaction never holds two
        # is_active=True rows at once, even momentarily: the partial unique
        # index above is checked per-statement, not just at commit.
        if not self.is_active:
            super().save(*args, **kwargs)
            return
        with transaction.atomic():
            AIModelConfig.objects.filter(is_active=True).exclude(
                pk=self.pk
            ).update(is_active=False)
            try:
                super().save(*args, **kwargs)
            except IntegrityError as exc:
                raise ActiveAIModelConfigConflictError(
                    "Another admin just changed the active AI model at the "
                    "same time. Reload and try again."
                ) from exc


class BetaSignup(models.Model):
    """
    A waitlist row, created before any User exists. This is triage, not
    authorization -- manual admin approval (a later slice) is the real gate.
    `normalized_email` (not `email`) carries the uniqueness constraint, since
    a raw-email unique index does nothing against `+tag` or Gmail-dot abuse;
    see services.normalize_email for the normalization rule it depends on.
    """

    email = models.EmailField()
    normalized_email = models.EmailField(unique=True)
    status = models.CharField(
        max_length=10, choices=BETA_SIGNUP_STATUSES, default="pending"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    approved_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approved_beta_signups",
    )
    invited_user = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="beta_signups",
    )
    # HMAC of the submitting client's IP, salted with SECRET_KEY -- never the
    # raw address. Enough to correlate abuse across signups without storing PII.
    signup_ip_hash = models.CharField(max_length=64, blank=True)
    converted_at = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        return f"{self.email} ({self.status})"


class IdentitySlugMixin(models.Model):
    """
    Maintains `name_slug` / `house_slug` from `name` / `house` on every save.

    Slugs are derived, never user-supplied (editable=False keeps them out of
    ModelForms and ModelSerializers). When save() is called with
    update_fields, the slug columns are appended whenever name or house is
    among them so a partial save cannot leave them stale.
    """

    # db_default: INSERTs from code that predates these columns (old
    # containers between `migrate` and recreate) must not hit NOT NULL.
    # db_index=False: nothing filters on a slug without `user`, and the
    # Fragrance (user, name_slug, house_slug) unique index serves those
    # lookups. Recommendation slugs are filtered/ordered by browse search and
    # A-Z ordering, but only after a user= filter narrows to that user's few
    # dozen rows, so a seq scan is cheap and no index is needed.
    name_slug = models.SlugField(
        max_length=300, allow_unicode=True, blank=True, default="", db_default="",
        db_index=False, editable=False,
    )
    house_slug = models.SlugField(
        max_length=300, allow_unicode=True, blank=True, default="", db_default="",
        db_index=False, editable=False,
    )

    class Meta:
        abstract = True

    def save(self, *args: object, **kwargs: object) -> None:
        base_slug = slugify_name(self.name)
        # Keep the "-dup<pk>" suffix the 0009 backfill gave a colliding legacy
        # row; recomputing the plain slug would make every later save of that
        # row (even notes-only) violate the identity constraint.
        keeps_suffix = self.pk is not None and is_disambiguated_slug(
            stored_slug=self.name_slug, name_slug=base_slug, pk=self.pk
        )
        if not keeps_suffix:
            self.name_slug = base_slug
        self.house_slug = slugify_house(self.house)
        update_fields = kwargs.get("update_fields")
        if update_fields is not None and {"name", "house"} & set(update_fields):
            kwargs["update_fields"] = {*update_fields, "name_slug", "house_slug"}
        super().save(*args, **kwargs)


class Fragrance(IdentitySlugMixin, models.Model):
    """
    The user's fragrane collection, managed directly through the app.

    This is the authoritative source for preference analysis
    """

    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="fragrances"
    )
    name = models.CharField(max_length=255)
    house = models.CharField(max_length=255)
    status = models.CharField(max_length=10, choices=FRAGRANCE_STATUSES)
    notes = models.TextField(
        blank=True
    )  # Users personal notes "I like it because..."
    added_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    source_recommendation = models.OneToOneField(
        "Recommendation",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="promoted_fragrance",
    )  # if a user records a fragrance from a recommendation, linking the recommendation record it came from

    class Meta:
        # Keyed on slugs, not raw name: same name from different houses is a
        # different fragrance and is allowed; case/accent variants of the same
        # name and house are the same fragrance and are not. name_slug keeps
        # concentration words, so EDT and EDP of one scent can coexist.
        constraints = [
            models.UniqueConstraint(
                fields=["user", "name_slug", "house_slug"],
                name="unique_fragrance_identity_per_user",
            ),
        ]


class FragranceEvaluation(IdentitySlugMixin, models.Model):
    """
    One "would I like this fragrance?" check. A small state machine
    (looking_up -> awaiting_confirmation -> evaluating -> done, any step may
    end in failed) driven by two Celery tasks and polled by the frontend.

    `candidates` are what the lookup found; the confirm request names one by
    index, so the identity and description that reach the model prompt are
    always server-derived. Not a Recommendation: an evaluation never feeds the
    pipeline's dedup guard.
    """

    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="evaluations"
    )
    query = models.CharField(max_length=200)  # raw user text, display only
    status = models.CharField(
        max_length=25, choices=EVALUATION_STATUSES, default="looking_up"
    )
    candidates = models.JSONField(default=list, blank=True)
    # Set on confirm. Blank until then, which IdentitySlugMixin slugs to "".
    name = models.CharField(max_length=255, blank=True)
    house = models.CharField(max_length=255, blank=True)
    source_url = models.URLField(blank=True)
    description = models.TextField(blank=True)  # the confirmed candidate's snippet
    description_grounded = models.BooleanField(default=False)
    profile = models.ForeignKey(
        PreferenceProfile, on_delete=models.SET_NULL, null=True, blank=True
    )
    profile_missing = models.BooleanField(default=False)
    would_enjoy = models.CharField(max_length=10, choices=EVALUATION_VERDICTS, blank=True)
    enjoy_reasoning = models.TextField(blank=True)
    summary = models.TextField(blank=True)
    is_duplicative = models.BooleanField(default=False)
    # [{fragrance_id, name, house, overlap, reason}], name/house as they were when evaluated.
    duplicates = models.JSONField(default=list, blank=True)
    # Pre-check, no model call: the Fragrance status when the confirmed identity is already in
    # the collection, else null.
    already_in_collection = models.CharField(
        max_length=10, choices=FRAGRANCE_STATUSES, null=True, blank=True
    )
    collection_match = models.ForeignKey(
        Fragrance, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    previously_recommended = models.BooleanField(default=False)
    provider_family = models.CharField(
        max_length=20, choices=AI_PROVIDER_FAMILIES, blank=True
    )
    provider_model_id = models.CharField(max_length=255, blank=True)
    celery_task_id = models.CharField(max_length=255, blank=True)
    error_message = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    # Last status change; the in-flight guard measures a stuck row from here, since a row can
    # wait in awaiting_confirmation for as long as the user likes.
    state_changed_at = models.DateTimeField(default=timezone.now)
    # The user's "delete". The row stays so quota (created_at count) and the in-flight guard
    # keep seeing it; only the API's queryset hides it.
    hidden_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["user", "created_at"], name="evaluation_user_created_idx"),
        ]


# Create your models here.
class FragranceConfig(models.Model):
    """Per-user configuration.  One config per user"""

    user = models.OneToOneField(
        User, on_delete=models.CASCADE, related_name="fragrance_config"
    )
    recipient_email = models.EmailField(
        help_text="The email we will deliver fragrance recommendations to"
    )
    # Fragrance Recommendation Schedule
    frequency = models.CharField(
        max_length=10, choices=FREQUENCIES, default="monthly"
    )
    run_hour = models.PositiveIntegerField(default=9)
    run_day_of_week = models.PositiveIntegerField(
        default=1
    )  # Only weekly (0=Sun, 1=Mon, etc)
    run_day_of_month = models.PositiveIntegerField(default=1)
    run_month = models.PositiveBigIntegerField(default=1)


class PendingEmailChange(models.Model):
    """
    A requested, not-yet-confirmed change of one of a user's two outbound
    addresses: `delivery` (FragranceConfig.recipient_email, the picks and
    failure notices) or `receipt` (the Stripe Customer's email). At most one
    row per (user, purpose); a new request replaces it in place with a fresh
    `nonce`, which is what retires the previous link. The verified address
    lives on the target model and this row never feeds delivery. `address` is
    stored lower-cased and trimmed. Deleting the row (confirm or cancel) is
    what makes a link single-use.
    """

    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="pending_email_changes"
    )
    purpose = models.CharField(max_length=10, choices=RECIPIENT_PURPOSES)
    address = models.EmailField()
    nonce = models.CharField(max_length=64)
    expires_at = models.DateTimeField()
    # When a link was last queued; blank means the last queue attempt failed,
    # so the resend gap does not apply.
    last_sent_at = models.DateTimeField(null=True, blank=True)
    # Stripe replays a first-attempt failure for a reused idempotency key, so
    # each confirm attempt of one request uses its own key suffix. Reset by a
    # new request (new nonce).
    confirm_attempts = models.PositiveSmallIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "purpose"], name="unique_pending_email_change_per_purpose"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.purpose} change for user {self.user_id}"


class RecipientChangeAttempt(models.Model):
    """
    One accepted request to change (`change`, wrong password included) or
    re-send (`resend`) a recipient-address confirmation. The DB-backed hourly
    cap in recipient.consume_attempt counts these, so the limit holds with
    Redis down. Refused requests are not recorded (retrying never extends a
    lockout); rows older than the window are pruned on write.
    """

    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="recipient_change_attempts",
        db_index=False,
    )
    purpose = models.CharField(max_length=10, choices=RECIPIENT_PURPOSES)
    action = models.CharField(max_length=10)
    created_at = models.DateTimeField()

    class Meta:
        indexes = [
            models.Index(
                fields=["user", "purpose", "action", "created_at"],
                name="recipient_attempt_window_idx",
            ),
            models.Index(fields=["created_at"], name="recipient_attempt_created_idx"),
        ]


class ProcessedPayment(models.Model):
    """
    Grant-level idempotency, keyed on the Stripe **invoice** id, not the
    PaymentIntent id. One invoice is one billing period is one grant; a
    single PaymentIntent can settle several invoices, so keying on it would
    under-grant. The insert happens inside the same transaction that extends
    Subscription.access_expires_at, so a concurrent double-call loses the
    race on this unique constraint rather than granting two periods.
    """

    stripe_invoice_id = models.CharField(max_length=255, unique=True)
    stripe_payment_intent_id = models.CharField(max_length=255, blank=True)
    stripe_subscription_id = models.CharField(max_length=255, blank=True)
    subscription = models.ForeignKey(
        Subscription,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="processed_payments",
    )
    amount_paid_cents = models.PositiveIntegerField()
    applied_at = models.DateTimeField(auto_now_add=True)
    period_end = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        return self.stripe_invoice_id


class Recommendation(IdentitySlugMixin, models.Model):
    """
    A single frangrance pick from a single run.
    Serves as a permanent degdupilication guard and can be used to generate Fragrance records if the user tries a recommendation and provides feedback.
    """

    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="recommendations"
    )
    run = models.ForeignKey(
        RecommendationRun, on_delete=models.CASCADE, related_name="picks"
    )
    name = models.CharField(max_length=255)
    house = models.CharField(max_length=255)
    status = models.CharField(
        max_length=10, choices=PICK_STATUSES, default="confirmed"
    )
    rationale = models.TextField()  # LLM generated: why was this recommended?
    search_source_url = models.URLField(blank=True)


class StripeEvent(models.Model):
    """
    Delivery-level idempotency: stops Stripe's duplicate *deliveries* of the
    same event id. This is distinct from ProcessedPayment, which stops a
    *period being granted twice* for the same money -- the webhook and the
    Checkout success page reach the same fulfillment function by different
    routes, and only one of them has an event id.
    """

    stripe_event_id = models.CharField(max_length=255, unique=True)
    event_type = models.CharField(max_length=255)
    stripe_created = models.DateTimeField(null=True, blank=True)
    received_at = models.DateTimeField(auto_now_add=True)
    processed_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=STRIPE_EVENT_STATUSES, default="received")
    error = models.TextField(blank=True)
    payload = models.JSONField(default=dict, blank=True)

    def __str__(self) -> str:
        return f"{self.stripe_event_id} ({self.event_type}, {self.status})"
