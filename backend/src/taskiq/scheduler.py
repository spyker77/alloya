from taskiq import TaskiqScheduler
from taskiq.schedule_sources import LabelScheduleSource

from src.taskiq import broker  # Also registers all task modules via __init__.py.

scheduler = TaskiqScheduler(broker=broker, sources=[LabelScheduleSource(broker)])
