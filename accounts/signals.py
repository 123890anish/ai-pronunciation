"""Signals to synchronize User records (including password resets) with MongoDB Atlas."""

from __future__ import annotations

from django.contrib.auth.models import User
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from db.mongo import delete_user_from_mongo, should_auto_sync, sync_user_to_mongo


@receiver(post_save, sender=User)
def sync_user_on_save(sender, instance, **kwargs):
    if should_auto_sync():
        sync_user_to_mongo(instance)


@receiver(post_delete, sender=User)
def delete_user_on_delete(sender, instance, **kwargs):
    if instance.pk is not None and should_auto_sync():
        delete_user_from_mongo(instance.pk)
