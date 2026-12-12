"""Background worker store. Its words differ from app/jobs.py."""
from enum import Enum

class WorkerJobStatus(str, Enum):
    PENDING = "pending"
    INDEXING = "indexing"
    COMPLETED = "completed"
    FAILED = "failed"
