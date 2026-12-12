# PostgreSQL aborted the transaction (it is rolled back) because of a deadlock (40P01) or a serialization failure
# (40001): nothing was saved and the same request may simply be sent again (R7).
RETRYABLE_PGCODES = {"40P01", "40001"}
RETRY_MESSAGE = "Another request changed the same data at the same moment; please retry"


def is_retryable(exc: Exception) -> bool:
    return getattr(getattr(exc, "orig", None), "pgcode", None) in RETRYABLE_PGCODES


class DomainError(Exception):
    def __init__(self, status: int, message: str, detail=None):
        self.status, self.message, self.detail = status, message, detail
