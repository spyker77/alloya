from taskiq import TaskiqScheduler
from taskiq.schedule_sources import LabelScheduleSource

from src.logging_config import setup_logging
from src.taskiq import broker  # Also registers all task modules via __init__.py.

setup_logging()

scheduler = TaskiqScheduler(broker=broker, sources=[LabelScheduleSource(broker)])
