"""Resolve channel authorization and record immutable revision promotions."""
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from core.choices import DataSourceStatusChoices

from .application_models import ApplicationPromotion, ChannelApplication, Membership


def channel_targets(device_id, application_id=None):
    memberships = Membership.objects.filter(device_id=device_id, channel__enabled=True).values("channel_id")
    targets = ChannelApplication.objects.filter(
        channel_id__in=memberships, application__archived=False, revision__isnull=False,
    ).select_related("channel", "revision").order_by("channel__name", "pk")
    return targets.filter(application_id=application_id) if application_id else targets


@transaction.atomic
def promote_revision(target, revision, actor, reason, *, source_channel=None, requester=None, automatic=False):
    target = ChannelApplication.objects.select_for_update().get(pk=target.pk)
    if revision.application_id != target.application_id or target.application.archived or not target.channel.enabled:
        raise ValidationError(_("The revision cannot be authorized for this channel."))
    if source_channel and not ChannelApplication.objects.filter(
        channel=source_channel, application=target.application, revision=revision,
    ).exists():
        raise ValidationError(_("The source channel does not authorize this revision."))
    if target.revision_id == revision.pk:
        return None
    latest = target.promotions.filter(actor=actor).first() if automatic else None
    if (latest and latest.revision_id == revision.pk and latest.previous_id == target.revision_id
            and latest.state != ApplicationPromotion.State.APPROVED):
        return None
    pending = target.channel.approval or (automatic and target.channel.confirmation)
    promotion = ApplicationPromotion.objects.create(
        target=target, revision=revision, previous=target.revision, source_channel=source_channel,
        actor=actor, requester_id=requester, reason=reason,
        state=ApplicationPromotion.State.PENDING if pending else ApplicationPromotion.State.APPROVED,
    )
    if not pending:
        target.revision = revision
        target.save(update_fields=("revision", "last_updated"))
    return promotion


@transaction.atomic
def review_promotion(promotion, user, approve):
    target = ChannelApplication.objects.select_for_update().get(pk=promotion.target_id)
    promotion = ApplicationPromotion.objects.select_for_update().get(pk=promotion.pk)
    if promotion.state != ApplicationPromotion.State.PENDING:
        raise ValidationError(_("The promotion was already reviewed."))
    if promotion.requester_id == user.pk:
        raise ValidationError(_("Another user must review this promotion."))
    if approve:
        if not target.channel.enabled or target.application.archived or target.revision_id != promotion.previous_id:
            raise ValidationError(_("The channel or its authorized revision changed. Reject this request and create another."))
        target.revision_id = promotion.revision_id
        target.save(update_fields=("revision", "last_updated"))
    promotion.snapshot()
    promotion.state = ApplicationPromotion.State.APPROVED if approve else ApplicationPromotion.State.REJECTED
    promotion.reviewer = user.get_username()
    promotion.reviewed_at = timezone.now()
    promotion.save()


def follow_sources():
    targets = ChannelApplication.objects.filter(
        policy=ChannelApplication.Policy.FOLLOW, channel__enabled=True, application__archived=False,
        origin__error="", origin__source__enabled=True, origin__source__status=DataSourceStatusChoices.COMPLETED,
    ).select_related("origin__source", "channel")
    for target in targets:
        observation = target.origin.observations.first()
        source = target.origin.source
        if (observation and observation.synced_at == source.last_synced
                and (source.last_updated is None or source.last_updated <= source.last_synced)):
            promote_revision(target, observation.revision, "NetBox", str(_("Synchronized source")), automatic=True)


def rollback_authorized(revision, targets):
    return all(
        not target.channel.approval or target.revision_id == revision.pk or target.promotions.filter(
            revision=revision, state=ApplicationPromotion.State.APPROVED,
        ).exists()
        for target in targets
    )
