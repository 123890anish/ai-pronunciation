"""Signals to synchronize Assessment records with MongoDB Atlas."""

from __future__ import annotations

from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from assessments.models import Assessment
from db.mongo import delete_assessment_from_mongo, should_auto_sync, sync_assessment_to_mongo


@receiver(post_save, sender=Assessment)
def sync_assessment_on_save(sender, instance, **kwargs):
    if should_auto_sync():
        sync_assessment_to_mongo(instance)


@receiver(post_delete, sender=Assessment)
def delete_assessment_on_delete(sender, instance, **kwargs):
    if instance.pk is not None and should_auto_sync():
        delete_assessment_from_mongo(instance.pk)
