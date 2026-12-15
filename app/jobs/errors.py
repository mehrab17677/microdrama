class TransientError(Exception):
    """HTTP 429, 5xx or a timeout: the worker retries in place with backoff."""


class PermanentError(Exception):
    """The attempt failed. The repair logic (guide section 11) decides what happens next."""


class AmbiguousSubmit(PermanentError):
    """A paid request was sent and its answer was lost (read timeout, dropped connection): the vendor may have accepted and charged it.
    With config ambiguous_submission_guard on, the worker parks the job as 'ambiguous' for a person instead of failing and resending it."""
