"""Braintrust tracing. Every comic is one trace: script -> character sheet -> panels (attempts + QA).

Only text and image URLs are logged, never base64 image data, which keeps Braintrust data usage tiny.
Without BRAINTRUST_API_KEY every call here is a no-op.
"""
import logging

import braintrust

from . import config

log = logging.getLogger(__name__)
_logger = None


def init():
    global _logger
    if _logger is None and config.BRAINTRUST_API_KEY:
        try:
            _logger = braintrust.init_logger(project=config.BRAINTRUST_PROJECT,
                                             api_key=config.BRAINTRUST_API_KEY, async_flush=True)
        except Exception as e:
            log.warning("Braintrust logging disabled: %s", e)
    return _logger


def span(name: str, type: str = "task", **event):
    """Context manager for a span; nests under the current span. No-op when logging is off."""
    if init() is None:
        return braintrust.NOOP_SPAN
    return braintrust.start_span(name=name, type=type, **event)


def feedback(span_id: str, rating: int, comment: str | None = None, user: str | None = None):
    """Attach a 👍 (1) / 👎 (0) from the website to a comic's trace."""
    if init() is None or not span_id:
        return
    try:
        _logger.log_feedback(id=span_id, scores={"user_rating": rating}, comment=comment,
                             metadata={"user": user} if user else None, source="external")
    except Exception as e:
        log.warning("feedback not logged: %s", e)


def flush():
    if _logger is not None:
        try:
            _logger.flush()
        except Exception as e:
            log.warning("flush failed: %s", e)
