# Adds the 'community' notification kind (direct messages) and the matching
# per-user category opt-out, ON by default like every other category. The
# seeded kind setting hard-disables email: a DM is a private, ephemeral chat
# message and must never land in an inbox, regardless of the admin-editable
# per-kind fallback that every other kind exposes.
from django.db import migrations, models


def seed_community_kind(apps, schema_editor):
    NotificationKindSetting = apps.get_model('notifications', 'NotificationKindSetting')
    NotificationKindSetting.objects.update_or_create(
        kind='community',
        defaults={
            'send_push': True,
            'send_email': False,
            'email_only_if_push_failed': True,
        },
    )


def unseed_community_kind(apps, schema_editor):
    NotificationKindSetting = apps.get_model('notifications', 'NotificationKindSetting')
    NotificationKindSetting.objects.filter(kind='community').delete()


class Migration(migrations.Migration):

    dependencies = [
        ('notifications', '0008_broadcast_external_ref_alter_broadcast_status'),
    ]

    operations = [
        migrations.AddField(
            model_name='notificationpreference',
            name='community',
            field=models.BooleanField(default=True),
        ),
        migrations.AlterField(
            model_name='broadcast',
            name='kind',
            field=models.CharField(choices=[('birthday_gift', 'Birthday gift'), ('announcement', 'Announcement'), ('recommendations', 'Beer recommendations'), ('transactional', 'Transactional (orders, rewards)'), ('raffle', 'Raffle (campaigns & draws)'), ('community', 'Community (direct messages)')], default='announcement', help_text='Decides whether an email follows the push - see Notification delivery settings.', max_length=50),
        ),
        migrations.AlterField(
            model_name='notificationdelivery',
            name='kind',
            field=models.CharField(choices=[('birthday_gift', 'Birthday Gift'), ('announcement', 'Announcement'), ('recommendations', 'Recommendations'), ('transactional', 'Transactional'), ('raffle', 'Raffle'), ('community', 'Community')], max_length=50),
        ),
        migrations.AlterField(
            model_name='notificationkindsetting',
            name='kind',
            field=models.CharField(choices=[('birthday_gift', 'Birthday gift'), ('announcement', 'Announcement'), ('recommendations', 'Beer recommendations'), ('transactional', 'Transactional (orders, rewards)'), ('raffle', 'Raffle (campaigns & draws)'), ('community', 'Community (direct messages)')], max_length=50, unique=True),
        ),
        migrations.RunPython(seed_community_kind, unseed_community_kind),
    ]
