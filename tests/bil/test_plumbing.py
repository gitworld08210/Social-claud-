"""Property-based + example tests for the BIL outbound request plumbing.

Targets :mod:`twitter_clone.bil.plumbing` and validates three design
properties:

* **Property 14 -- Auth token attachment** (Requirements 2.4, 11.1): every
  outbound request carries the current ``Auth_Token`` from the auth provider.
* **Property 15 -- Error normalization** (Requirement 2.5): every backend
  failure/timeout becomes a normalized typed ``Err`` and never escapes as an
  exception.
* **Property 19 -- Token never logged** (Requirement 11.4): the auth token (and
  any ``Bearer`` credential) is scrubbed from log output at every level.

The plumbing's auth seam is the narrow :class:`AuthProvider` protocol
(``current_token``/``handle_unauthorized``/``wait_until_ready``/``is_ready``).
``FakeAuthManager`` implements the broader ``AuthManager`` contract but not that
protocol, so these tests use a small in-test :class:`StubAuthProvider` double
that satisfies ``AuthProvider`` exactly and records its interactions.
"""

from __future__ import annotations

import logging

import pytest
from hypothesis import given
from hypothesis import strategies as st

from twitter_clone.bil.plumbing import (
    AUTHORIZATION_HEADER,
    REDACTED,
    AuthProvider,
    RequestPlumbing,
    TokenRedactingFilter,
    TransportConnectionError,
    TransportError,
    TransportStatusError,
    TransportTimeoutError,
    attach_token,
    kind_for_status,
    normalize_exception,
    redact_token,
)
from twitter_clone.bil.result import Err, ErrorKind, Ok
from twitter_clone.bil.types import AuthToken

# ---------------------------------------------------------------------------
# Test doubles + strategies
# ---------------------------------------------------------------------------


class StubAuthProvider:
    """Minimal :class:`AuthProvider` double with controllable token + counters.

    Structurally satisfies the ``AuthProvider`` protocol the plumbing depends
    on. ``handle_unauthorized``/``wait_until_ready`` never block or raise, so
    they are safe to drive from property tests.
    """

    def __init__(self, token: AuthToken | None = None) -> None:
        self._token = token
        self.handle_unauthorized_calls = 0
        self.wait_calls = 0

    def set_token(self, token: AuthToken | None) -> None:
        self._token = token

    # -- AuthProvider protocol ------------------------------------------
    def current_token(self) -> AuthToken | None:
        return self._token

    def handle_unauthorized(self) -> object:
        self.handle_unauthorized_calls += 1
        return None

    def wait_until_ready(self, timeout: float | None = None) -> bool:
        self.wait_calls += 1
        return True

    def is_ready(self) -> bool:
        return True


class _ListHandler(logging.Handler):
    """Captures fully-formatted log lines into ``self.lines`` for assertions."""

    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(self.format(record))


def _token_values() -> st.SearchStrategy[str]:
    """Non-empty, whitespace-free printable token strings."""
    return st.text(
        alphabet=st.characters(min_codepoint=33, max_codepoint=126),
        min_size=3,
        max_size=48,
    )


def _header_maps() -> st.SearchStrategy[dict[str, str]]:
    """Arbitrary (non-Authorization) extra header maps."""
    names = st.text(
        alphabet=st.characters(min_codepoint=65, max_codepoint=90), min_size=1, max_size=12
    ).filter(lambda n: n.lower() != AUTHORIZATION_HEADER.lower())
    return st.dictionaries(names, st.text(max_size=20), max_size=4)


# All status codes the plumbing categorizes precisely (mirrors the design).
_KNOWN_STATUS = {
    400: ErrorKind.VALIDATION,
    401: ErrorKind.UNAUTHORIZED,
    403: ErrorKind.FORBIDDEN,
    404: ErrorKind.NOT_FOUND,
    408: ErrorKind.TIMEOUT,
    409: ErrorKind.CONFLICT,
    422: ErrorKind.VALIDATION,
    429: ErrorKind.RATE_LIMITED,
}


def _expected_kind(status: int) -> ErrorKind:
    if status in _KNOWN_STATUS:
        return _KNOWN_STATUS[status]
    if 500 <= status <= 599:
        return ErrorKind.SERVER
    return ErrorKind.UNKNOWN


# ===========================================================================
# Property 14 -- Auth token attachment (3.3)
# ===========================================================================


class TestAuthTokenAttachment:
    """Feature: twitter-clone-social-platform, Property 14: Auth token
    attachment -- every outbound BIL request carries the current Auth_Token
    from the Auth_Manager.

    Validates: Requirements 2.4, 11.1
    """

    def test_stub_satisfies_auth_provider_protocol(self) -> None:
        # The double must structurally match the seam the plumbing depends on.
        assert isinstance(StubAuthProvider(), AuthProvider)

    def test_attach_token_adds_bearer_header(self) -> None:
        headers = attach_token({"X-Trace": "1"}, AuthToken(value="secret"))
        assert headers[AUTHORIZATION_HEADER] == "Bearer secret"
        assert headers["X-Trace"] == "1"

    def test_attach_token_omits_header_when_token_none(self) -> None:
        headers = attach_token({"X-Trace": "1"}, None)
        assert AUTHORIZATION_HEADER not in headers
        assert headers == {"X-Trace": "1"}

    def test_attach_token_does_not_mutate_input(self) -> None:
        original = {"X-Trace": "1"}
        attach_token(original, AuthToken(value="secret"))
        assert original == {"X-Trace": "1"}

    @given(value=_token_values(), extra=_header_maps())
    def test_authorized_headers_carry_current_token(
        self, value: str, extra: dict[str, str]
    ) -> None:
        """Feature: twitter-clone-social-platform, Property 14: authorized_headers
        attaches the provider's current token. Validates: Requirements 2.4, 11.1.
        """
        auth = StubAuthProvider(AuthToken(value=value))
        plumbing = RequestPlumbing(auth, logger=logging.getLogger("test.bil.p14a"))

        headers = plumbing.authorized_headers(extra)

        assert headers[AUTHORIZATION_HEADER] == f"Bearer {value}"
        # Extra headers are preserved untouched alongside the credential.
        for name, val in extra.items():
            assert headers[name] == val

    @given(value=_token_values())
    def test_build_request_attaches_current_token(self, value: str) -> None:
        """Feature: twitter-clone-social-platform, Property 14: build_request emits
        a RequestContext carrying the current token. Validates: Requirements 2.4, 11.1.
        """
        auth = StubAuthProvider(AuthToken(value=value))
        plumbing = RequestPlumbing(auth, logger=logging.getLogger("test.bil.p14b"))

        ctx = plumbing.build_request("GET", "/feed")

        assert ctx.headers[AUTHORIZATION_HEADER] == f"Bearer {value}"

    def test_build_request_omits_header_when_unauthenticated(self) -> None:
        auth = StubAuthProvider(None)
        plumbing = RequestPlumbing(auth, logger=logging.getLogger("test.bil.p14c"))

        ctx = plumbing.build_request("GET", "/feed")

        assert AUTHORIZATION_HEADER not in ctx.headers

    @given(first=_token_values(), second=_token_values())
    def test_headers_reflect_freshest_token(self, first: str, second: str) -> None:
        """The token is read at call time, so a rotated token is reflected on the
        next request. Validates: Requirements 2.4, 11.1.
        """
        auth = StubAuthProvider(AuthToken(value=first))
        plumbing = RequestPlumbing(auth, logger=logging.getLogger("test.bil.p14d"))

        assert plumbing.authorized_headers()[AUTHORIZATION_HEADER] == f"Bearer {first}"
        auth.set_token(AuthToken(value=second))
        assert plumbing.authorized_headers()[AUTHORIZATION_HEADER] == f"Bearer {second}"


# ===========================================================================
# Property 15 -- Error normalization (3.4)
# ===========================================================================


class TestErrorNormalization:
    """Feature: twitter-clone-social-platform, Property 15: Error normalization
    -- any backend failure or timeout yields a normalized typed error result.

    Validates: Requirements 2.5
    """

    @pytest.mark.parametrize(
        ("status", "expected"),
        [
            (400, ErrorKind.VALIDATION),
            (401, ErrorKind.UNAUTHORIZED),
            (403, ErrorKind.FORBIDDEN),
            (404, ErrorKind.NOT_FOUND),
            (408, ErrorKind.TIMEOUT),
            (409, ErrorKind.CONFLICT),
            (422, ErrorKind.VALIDATION),
            (429, ErrorKind.RATE_LIMITED),
            (500, ErrorKind.SERVER),
            (503, ErrorKind.SERVER),
            (599, ErrorKind.SERVER),
            (418, ErrorKind.UNKNOWN),
            (200, ErrorKind.UNKNOWN),
        ],
    )
    def test_kind_for_status_examples(self, status: int, expected: ErrorKind) -> None:
        assert kind_for_status(status) is expected

    @given(status=st.integers(min_value=100, max_value=599))
    def test_kind_for_status_matches_spec(self, status: int) -> None:
        """Feature: twitter-clone-social-platform, Property 15: status codes map onto
        the closed ErrorKind set per the design. Validates: Requirements 2.5.
        """
        assert kind_for_status(status) is _expected_kind(status)

    def test_normalize_timeout_exceptions(self) -> None:
        assert normalize_exception(TransportTimeoutError()).kind is ErrorKind.TIMEOUT
        assert normalize_exception(TimeoutError()).kind is ErrorKind.TIMEOUT

    def test_normalize_network_exceptions(self) -> None:
        assert normalize_exception(TransportConnectionError()).kind is ErrorKind.NETWORK
        assert normalize_exception(ConnectionError()).kind is ErrorKind.NETWORK
        assert normalize_exception(OSError()).kind is ErrorKind.NETWORK
        # A bare TransportError (unspecialized) is treated as a network fault.
        assert normalize_exception(TransportError()).kind is ErrorKind.NETWORK

    @given(status=st.integers(min_value=100, max_value=599))
    def test_normalize_status_error_carries_code_and_kind(self, status: int) -> None:
        """Feature: twitter-clone-social-platform, Property 15: a TransportStatusError
        normalizes to its mapped kind and preserves the code. Validates: Requirements 2.5.
        """
        error = normalize_exception(TransportStatusError(status))
        assert error.kind is _expected_kind(status)
        assert error.status_code == status

    @given(message=st.text(max_size=30))
    def test_unknown_exceptions_become_unknown(self, message: str) -> None:
        """Feature: twitter-clone-social-platform, Property 15: unrecognized errors
        normalize to UNKNOWN (still typed, never raised). Validates: Requirements 2.5.
        """
        error = normalize_exception(ValueError(message))
        assert error.kind is ErrorKind.UNKNOWN

    def test_retryable_kinds_are_flagged(self) -> None:
        assert normalize_exception(TransportTimeoutError()).retryable is True
        assert normalize_exception(TransportConnectionError()).retryable is True
        assert normalize_exception(TransportStatusError(429)).retryable is True
        assert normalize_exception(TransportStatusError(503)).retryable is True
        # Non-transient failures are not flagged retryable.
        assert normalize_exception(TransportStatusError(404)).retryable is False
        assert normalize_exception(ValueError()).retryable is False

    def test_execute_returns_ok_on_success(self) -> None:
        auth = StubAuthProvider(AuthToken(value="t"))
        plumbing = RequestPlumbing(auth, logger=logging.getLogger("test.bil.p15a"))

        result = plumbing.execute(lambda: 42)

        assert isinstance(result, Ok)
        assert result.value == 42

    @given(
        exc=st.one_of(
            st.builds(TransportTimeoutError),
            st.builds(TimeoutError),
            st.builds(TransportConnectionError),
            st.builds(ConnectionError),
            st.builds(OSError),
            st.builds(TransportError),
            st.builds(TransportStatusError, st.integers(min_value=100, max_value=599)),
            st.builds(ValueError),
            st.builds(RuntimeError),
            st.builds(KeyError),
        )
    )
    def test_execute_never_lets_exceptions_escape(self, exc: BaseException) -> None:
        """Feature: twitter-clone-social-platform, Property 15: execute always returns
        Ok/Err and never raises, whatever the operation throws. Validates: Requirements 2.5.
        """
        auth = StubAuthProvider(AuthToken(value="t"))
        plumbing = RequestPlumbing(auth, logger=logging.getLogger("test.bil.p15b"))

        def operation() -> int:
            raise exc

        result = plumbing.execute(operation)

        assert isinstance(result, (Ok, Err))
        assert isinstance(result, Err)
        assert isinstance(result.error.kind, ErrorKind)

    def test_execute_recovers_unauthorized_then_retries_once(self) -> None:
        # First call -> 401; recovery refreshes; retry succeeds.
        auth = StubAuthProvider(AuthToken(value="t"))
        plumbing = RequestPlumbing(auth, logger=logging.getLogger("test.bil.p15c"))
        calls: list[int] = []

        def operation() -> str:
            calls.append(1)
            if len(calls) == 1:
                raise TransportStatusError(401)
            return "ok"

        result = plumbing.execute(operation)

        assert isinstance(result, Ok)
        assert result.value == "ok"
        assert auth.handle_unauthorized_calls == 1
        assert len(calls) == 2

    def test_execute_persistent_unauthorized_returns_err(self) -> None:
        auth = StubAuthProvider(AuthToken(value="t"))
        plumbing = RequestPlumbing(auth, logger=logging.getLogger("test.bil.p15d"))

        def operation() -> str:
            raise TransportStatusError(401)

        result = plumbing.execute(operation)

        assert isinstance(result, Err)
        assert result.error.kind is ErrorKind.UNAUTHORIZED
        # Recovery is attempted exactly once before giving up.
        assert auth.handle_unauthorized_calls == 1


# ===========================================================================
# Property 19 -- Token never logged (3.5)
# ===========================================================================


class TestTokenNeverLogged:
    """Feature: twitter-clone-social-platform, Property 19: Token never logged
    -- for any logged event at any level, serialized log output does not contain
    the Auth_Token.

    Validates: Requirements 11.4
    """

    def test_redact_token_scrubs_literal_value(self) -> None:
        out = redact_token("using token=supersecret now", "supersecret")
        assert "supersecret" not in out
        assert REDACTED in out

    def test_redact_token_scrubs_bearer_credential_without_known_value(self) -> None:
        # Even when the live value is unknown (None), a Bearer credential is scrubbed.
        out = redact_token("Authorization: Bearer abc123xyz", None)
        assert "abc123xyz" not in out
        assert f"Bearer {REDACTED}" in out

    def test_redact_token_is_case_insensitive_for_scheme(self) -> None:
        out = redact_token("header bearer abc123xyz trailing", None)
        assert "abc123xyz" not in out

    @given(token=_token_values(), message=st.text(max_size=80))
    def test_redact_token_removes_token_from_any_message(
        self, token: str, message: str
    ) -> None:
        """Feature: twitter-clone-social-platform, Property 19: redact_token removes
        every literal occurrence of the token. Validates: Requirements 11.4.
        """
        text = f"{message} token={token} bearer {token}"
        out = redact_token(text, token)
        assert token not in out

    def _build_logger(self, name: str, token_getter) -> tuple[logging.Logger, _ListHandler]:
        logger = logging.getLogger(name)
        logger.setLevel(logging.DEBUG)
        logger.handlers.clear()
        logger.filters.clear()
        logger.propagate = False
        handler = _ListHandler()
        handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
        logger.addHandler(handler)
        logger.addFilter(TokenRedactingFilter(token_getter))
        return logger, handler

    @pytest.mark.parametrize(
        "level",
        [logging.DEBUG, logging.INFO, logging.WARNING, logging.ERROR, logging.CRITICAL],
    )
    def test_filter_scrubs_token_at_every_level(self, level: int) -> None:
        """Feature: twitter-clone-social-platform, Property 19: the redaction filter
        scrubs the token at all levels, including DEBUG. Validates: Requirements 11.4.
        """
        token = "tok-LEVEL-secret"
        logger, handler = self._build_logger("test.bil.p19a", lambda: token)

        logger.log(level, "calling backend with token %s", token)

        assert handler.lines, "expected a captured log line"
        for line in handler.lines:
            assert token not in line
            assert REDACTED in line

    @given(token=_token_values(), message=st.text(max_size=80))
    def test_filter_scrubs_token_for_any_message(self, token: str, message: str) -> None:
        """Feature: twitter-clone-social-platform, Property 19: for any logged message
        the serialized output never contains the token. Validates: Requirements 11.4.
        """
        logger, handler = self._build_logger("test.bil.p19b", lambda: token)

        logger.debug("%s :: Authorization: Bearer %s", message, token)
        logger.info("plain %s", token)

        assert handler.lines
        for line in handler.lines:
            assert token not in line

    def test_filter_clears_args_after_rendering(self) -> None:
        # After filtering, the record carries no raw args that could re-leak.
        token = "argtoken-xyz"
        captured: list[logging.LogRecord] = []

        class _RecordKeeper(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                captured.append(record)

        logger = logging.getLogger("test.bil.p19c")
        logger.setLevel(logging.DEBUG)
        logger.handlers.clear()
        logger.filters.clear()
        logger.propagate = False
        keeper = _RecordKeeper()
        logger.addHandler(keeper)
        logger.addFilter(TokenRedactingFilter(lambda: token))

        logger.debug("token is %s", token)

        assert captured
        for record in captured:
            assert record.args == ()
            assert token not in record.getMessage()
