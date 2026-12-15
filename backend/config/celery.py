import os
from celery import Celery

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')

app = Celery('houseofbeers')
app.config_from_object('django.conf:settings', namespace='CELERY')
app.autodiscover_tasks()
# Bierhoppen tasks live in recommendations/tasks_swipe.py (kept out of the
# app's tasks.py); the default autodiscover only looks at `tasks`.
app.autodiscover_tasks(related_name='tasks_swipe')
# Nightly swipe-signal export to the Beer Recommender lives in
# recommendations/tasks_signals.py, same reason as tasks_swipe above.
app.autodiscover_tasks(related_name='tasks_signals')
