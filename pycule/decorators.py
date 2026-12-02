"""Decorators for Mcule API."""
from __future__ import absolute_import, division, print_function, unicode_literals
import logging
import time
import requests
from typing import Optional, Callable
from functools import wraps, partial
from ratelimit import limits, sleep_and_retry

from .callbacks import default_on_success

LOGGER = logging.getLogger("mcule:decorators")

# Get this from a .yaml file?
MCULE_MAXIMUM_REQUESTS_PER_MINUTE = 100
MCULE_MAXIMUM_REQUESTS_PER_DAY = 1000

# Enamine does not currently publish its API rate limits, so rather than
# pre-emptively throttling on guessed numbers, requests are retried with
# exponential backoff on HTTP 429 and transient server errors.
ENAMINE_RATE_LIMIT_MAX_RETRIES = 5
ENAMINE_RATE_LIMIT_INITIAL_BACKOFF_SECONDS = 1.0
ENAMINE_RATE_LIMIT_BACKOFF_MULTIPLIER = 2.0
ENAMINE_RATE_LIMIT_MAX_BACKOFF_SECONDS = 60.0


class RequestsPerMinuteExceeded(RuntimeError):
    """Exception raised when too many requests are sent in a minute."""

    pass


class RequestTimeoutNotElapsed(RuntimeError):
    """Exception raised when the timeout between requests has not elapsed."""

    pass


def enamine_rate_limit_retry(function: Callable) -> Callable:
    """
    Decorator that retries a request with exponential backoff whenever the
    Enamine API responds with HTTP 429 or a transient HTTP 500/502/503/504.

    Enamine does not publish its current rate limits, so this reacts to
    throttling as it is encountered (honouring a "Retry-After" header when
    present) instead of pre-emptively limiting calls on guessed numbers.
    Args:
        function (Callable): function to decorate. Must return a
            requests.models.Response.
    Returns:
        Callable: a function wrapped with the decorator.
    """

    @wraps(function)
    def _wrapper(*args, **kwargs):
        backoff = ENAMINE_RATE_LIMIT_INITIAL_BACKOFF_SECONDS
        response = function(*args, **kwargs)
        for attempt in range(1, ENAMINE_RATE_LIMIT_MAX_RETRIES + 1):
            if response.status_code not in (429, 500, 502, 503, 504):
                return response
            retry_after = response.headers.get("Retry-After")
            try:
                wait_seconds = float(retry_after) if retry_after else backoff
            except ValueError:
                wait_seconds = backoff
            LOGGER.warning(
                "Enamine API HTTP %s (retry %s/%s). Waiting %.1fs before retrying.",
                response.status_code,
                attempt,
                ENAMINE_RATE_LIMIT_MAX_RETRIES,
                wait_seconds,
            )
            time.sleep(wait_seconds)
            backoff = min(
                backoff * ENAMINE_RATE_LIMIT_BACKOFF_MULTIPLIER,
                ENAMINE_RATE_LIMIT_MAX_BACKOFF_SECONDS,
            )
            response = function(*args, **kwargs)
        return response

    return _wrapper


def mcule_api_limits(function: Callable) -> Callable:
    """
    Decorator to handle the limits in the MCule API.
    Args:
        function (Callable): function to decorate.
    Raises:
        RequestsPerMinuteExceeded: too many requests in a minute.
        RequestTimeoutNotElapsed: consecutive requests too close in time.
    Returns:
        Callable: a function wrapped with the decorator.
    """

    @sleep_and_retry
    @limits(calls=MCULE_MAXIMUM_REQUESTS_PER_DAY, period=86400)
    def _check_too_many_requests():
        return

    @sleep_and_retry
    @limits(calls=MCULE_MAXIMUM_REQUESTS_PER_MINUTE, period=60)
    def _check_too_frequent_requests():
        return

    @wraps(function)
    def _wrapper(*args, **kwargs):
        _check_too_many_requests()
        _check_too_frequent_requests()
        result = function(*args, **kwargs)
        return result

    return _wrapper


def handle_response(
    response: requests.models.Response,
    success_status_code: int = 200,
    on_success: Callable = default_on_success,
) -> dict:
    """
    Process a request response, logging common error statuses.
    Args:
        response (requests.models.Response): response from an API request.
        success_status_code (int): status expected on success.
        on_success (Callable): function to call on success.
    Returns:
        dict: on_success(response) if successful, otherwise {"response": response}.
    """
    if response.status_code == success_status_code:
        return on_success(response)
    elif response.status_code == 400:
        LOGGER.error("Bad request - probably a validation error")
        LOGGER.debug(response.text)
    elif response.status_code == 401:
        LOGGER.error("Unauthorised - check your API key")
        LOGGER.debug(response.text)
    elif response.status_code == 403:
        LOGGER.error("Permission denied")
        LOGGER.debug(response.text)
    elif response.status_code == 404:
        LOGGER.error("Not found")
        LOGGER.debug(response.text)
    elif response.status_code == 429:
        LOGGER.error("Too many requests made")
        LOGGER.debug(response.text)
    elif response.status_code == 500:
        LOGGER.error("Server error")
        LOGGER.debug(response.text)
    return {"response": response}


def response_handling(
    function: Optional[Callable] = None,
    success_status_code: int = 200,
    on_success: Callable = default_on_success,
) -> Callable:
    """
    Decorator to handle request responses.
    Args:
        function (Callable, optional): function to decorate.
        success_status_code (int): status expected on success.
        on_success (Callable): function to call on success.
    Returns:
        Callable: a function wrapped with the decorator.
    """
    if function is None:
        return partial(
            response_handling,
            success_status_code=success_status_code,
            on_success=on_success,
        )

    @wraps(function)
    def _wrapper(*args, **kwargs):
        response = function(*args, **kwargs)
        return handle_response(
            response, success_status_code=success_status_code, on_success=on_success
        )

    return _wrapper
