from django.db import migrations


def copy(apps, schema_editor):
    """Move each message's single picture into the new picture list."""
    Message = apps.get_model("poruke", "Message")
    MessagePicture = apps.get_model("poruke", "MessagePicture")
    for msg in Message.objects.exclude(media__isnull=True):
        MessagePicture.objects.create(message=msg, media_id=msg.media_id, position=0)
        msg.picture_count = 1
        msg.save(update_fields=["picture_count"])


def back(apps, schema_editor):
    Message = apps.get_model("poruke", "Message")
    MessagePicture = apps.get_model("poruke", "MessagePicture")
    for link in MessagePicture.objects.filter(position=0):
        Message.objects.filter(pk=link.message_id).update(media_id=link.media_id)


class Migration(migrations.Migration):
    dependencies = [("poruke", "0004_message_pictures")]
    operations = [migrations.RunPython(copy, back)]
