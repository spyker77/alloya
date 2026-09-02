from datetime import timedelta
from uuid import uuid4

import jwt
import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials

from src.config import CONFIG
from src.enums.common import TokenTypeEnum
from src.handlers.call_helpers.constants import LIMITS
from src.security.jwt import (
    DEMO_TOKEN_TTL,
    SessionScope,
    create_access_token,
    create_demo_token,
    create_refresh_token,
    create_reset_token,
    create_stream_token,
    create_verify_token,
    decode_demo_token,
    decode_refresh_token,
    decode_reset_token,
    decode_stream_token,
    decode_token,
    decode_verify_token,
    verify_token,
)


def test_create_access_token():
    user_id = uuid4()

    token = create_access_token(user_id, uuid4())

    assert isinstance(token, str)
    assert len(token) > 50
    payload = jwt.decode(token, CONFIG.SECRET_KEY, algorithms=["HS256"])
    assert payload["sub"] == str(user_id)
    assert "exp" in payload
    assert "iat" in payload


def test_create_access_token_custom_expiry():
    user_id = uuid4()

    token = create_access_token(user_id, uuid4(), expires_delta=timedelta(hours=1))

    payload = jwt.decode(token, CONFIG.SECRET_KEY, algorithms=["HS256"])
    assert payload["sub"] == str(user_id)


def test_verify_token_valid():
    user_id = uuid4()
    token = create_access_token(user_id, uuid4())
    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)

    result = verify_token(credentials)

    assert result is not None
    assert result.user_id == user_id


def test_verify_token_invalid():
    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials="invalid_token")

    with pytest.raises(HTTPException) as exc_info:
        verify_token(credentials)

    assert exc_info.value.status_code == 401
    assert "Не удалось проверить" in exc_info.value.detail


def test_verify_token_expired():
    user_id = uuid4()
    token = create_access_token(user_id, uuid4(), expires_delta=timedelta(seconds=-1))
    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)

    with pytest.raises(HTTPException) as exc_info:
        verify_token(credentials)

    assert exc_info.value.status_code == 401
    assert "истёк" in exc_info.value.detail.lower()


def test_verify_token_missing_sub():
    token = jwt.encode({"type": "access", "exp": 9999999999, "iat": 1234567890}, CONFIG.SECRET_KEY, algorithm="HS256")
    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)

    with pytest.raises(HTTPException) as exc_info:
        verify_token(credentials)

    assert exc_info.value.status_code == 401
    assert "Недействительное содержимое токена" in exc_info.value.detail


def test_verify_token_malformed():
    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials="not.a.jwt")

    with pytest.raises(HTTPException) as exc_info:
        verify_token(credentials)

    assert exc_info.value.status_code == 401


def test_verify_token_wrong_secret():
    user_id = uuid4()
    token = jwt.encode(
        {"sub": str(user_id), "exp": 9999999999, "iat": 1234567890},
        "wrong_secret".ljust(32, "x"),  # ≥32 bytes: PyJWT lints shorter HMAC keys per RFC 7518
        algorithm="HS256",
    )
    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)

    with pytest.raises(HTTPException) as exc_info:
        verify_token(credentials)

    assert exc_info.value.status_code == 401


def test_decode_token_valid():
    user_id = uuid4()
    token = create_access_token(user_id, uuid4())

    result = decode_token(token)

    assert result is not None
    assert result.user_id == user_id


@pytest.mark.parametrize(
    "make_token",
    [
        pytest.param(lambda: "invalid_token", id="invalid"),
        pytest.param(lambda: create_access_token(uuid4(), uuid4(), expires_delta=timedelta(seconds=-1)), id="expired"),
        pytest.param(
            lambda: jwt.encode({"exp": 9999999999, "iat": 1234567890}, CONFIG.SECRET_KEY, algorithm="HS256"),
            id="no_type",
        ),
        pytest.param(
            lambda: jwt.encode(
                {"type": "access", "exp": 9999999999, "iat": 1234567890}, CONFIG.SECRET_KEY, algorithm="HS256"
            ),
            id="missing_sub",
        ),
        pytest.param(lambda: create_demo_token(uuid4()), id="demo_token"),
    ],
)
def test_decode_token_returns_none(make_token):
    assert decode_token(make_token()) is None


def test_decode_refresh_token_valid():
    user_id = uuid4()
    workspace_id = uuid4()
    token = create_refresh_token(user_id, 3, workspace_id)

    result = decode_refresh_token(token)

    assert result is not None
    assert result.user_id == user_id
    assert result.token_version == 3
    assert result.active_workspace_id == workspace_id
    assert result.scope is SessionScope.WORKSPACE


def test_identity_session_tokens_have_no_workspace_affinity():
    user_id = uuid4()

    access = decode_token(create_access_token(user_id, None))
    refresh = decode_refresh_token(create_refresh_token(user_id, 4, None))

    assert access is not None
    assert refresh is not None
    assert access.scope is SessionScope.IDENTITY
    assert access.active_workspace_id is None
    assert refresh.scope is SessionScope.IDENTITY
    assert refresh.active_workspace_id is None


def test_refresh_token_rejects_malformed_workspace_affinity():
    token = jwt.encode(
        {
            "sub": str(uuid4()),
            "type": "refresh",
            "version": 1,
            "scope": "workspace",
            "active_workspace_id": "not-a-uuid",
            "exp": 9999999999,
        },
        CONFIG.SECRET_KEY,
        algorithm="HS256",
    )

    assert decode_refresh_token(token) is None


@pytest.mark.parametrize(
    "make_token",
    [
        pytest.param(lambda: create_access_token(uuid4(), uuid4()), id="access_token"),
        pytest.param(
            lambda: jwt.encode(
                {"type": "refresh", "exp": 9999999999, "iat": 1234567890}, CONFIG.SECRET_KEY, algorithm="HS256"
            ),
            id="missing_fields",
        ),
        pytest.param(
            lambda: jwt.encode(
                {"sub": str(uuid4()), "type": "refresh", "version": 1, "exp": 1, "iat": 0},
                CONFIG.SECRET_KEY,
                algorithm="HS256",
            ),
            id="expired",
        ),
        pytest.param(lambda: "not.a.valid.token", id="invalid"),
    ],
)
def test_decode_refresh_token_returns_none(make_token):
    assert decode_refresh_token(make_token()) is None


def test_create_demo_token():
    call_id = uuid4()

    token = create_demo_token(call_id)

    assert isinstance(token, str)
    assert len(token) > 50
    payload = jwt.decode(token, CONFIG.SECRET_KEY, algorithms=["HS256"])
    assert payload["sub"] == str(call_id)
    assert payload["type"] == "demo"
    assert "exp" in payload
    assert "iat" in payload


def test_demo_token_outlives_the_longest_call_and_post_call_delivery():
    assert DEMO_TOKEN_TTL.total_seconds() >= LIMITS.MAX_CALL_LENGTH + 5 * 60


def test_decode_demo_token_valid():
    call_id = uuid4()
    token = create_demo_token(call_id)

    result = decode_demo_token(token)

    assert result == call_id


@pytest.mark.parametrize(
    "make_token",
    [
        pytest.param(lambda: create_access_token(uuid4(), uuid4()), id="access_token"),
        pytest.param(
            lambda: jwt.encode(
                {"sub": str(uuid4()), "type": "demo", "exp": 1, "iat": 0},
                CONFIG.SECRET_KEY,
                algorithm="HS256",
            ),
            id="expired",
        ),
        pytest.param(
            lambda: jwt.encode(
                {"type": "demo", "exp": 9999999999, "iat": 1234567890},
                CONFIG.SECRET_KEY,
                algorithm="HS256",
            ),
            id="missing_sub",
        ),
        pytest.param(lambda: "not.a.valid.token", id="invalid"),
    ],
)
def test_decode_demo_token_returns_none(make_token):
    assert decode_demo_token(make_token()) is None


@pytest.mark.parametrize(
    "make_token",
    [
        pytest.param(lambda: create_refresh_token(uuid4(), 1, None), id="refresh"),
        pytest.param(lambda: create_demo_token(uuid4()), id="demo"),
        pytest.param(
            lambda: jwt.encode(
                {"sub": str(uuid4()), "exp": 9999999999, "iat": 1234567890},
                CONFIG.SECRET_KEY,
                algorithm="HS256",
            ),
            id="no_type",
        ),
    ],
)
def test_verify_token_rejects_wrong_type(make_token):
    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=make_token())

    with pytest.raises(HTTPException) as exc_info:
        verify_token(credentials)

    assert exc_info.value.status_code == 401
    assert "Недействительный тип токена" in exc_info.value.detail


def test_create_stream_token():
    call_id = uuid4()

    token = create_stream_token(call_id)

    assert isinstance(token, str)
    assert len(token) > 50
    payload = jwt.decode(token, CONFIG.SECRET_KEY, algorithms=["HS256"])
    assert payload["sub"] == str(call_id)
    assert payload["type"] == "stream"
    assert "exp" in payload
    assert "iat" in payload


def test_decode_stream_token_valid():
    call_id = uuid4()
    token = create_stream_token(call_id)

    assert decode_stream_token(token) == call_id


@pytest.mark.parametrize(
    "make_token",
    [
        pytest.param(lambda: create_access_token(uuid4(), uuid4()), id="access_token"),
        pytest.param(lambda: create_demo_token(uuid4()), id="demo_token"),
        pytest.param(
            lambda: jwt.encode(
                {"sub": str(uuid4()), "type": "stream", "exp": 1, "iat": 0},
                CONFIG.SECRET_KEY,
                algorithm="HS256",
            ),
            id="expired",
        ),
        pytest.param(
            lambda: jwt.encode(
                {"type": "stream", "exp": 9999999999, "iat": 1234567890},
                CONFIG.SECRET_KEY,
                algorithm="HS256",
            ),
            id="missing_sub",
        ),
        pytest.param(lambda: "not.a.valid.token", id="invalid"),
    ],
)
def test_decode_stream_token_returns_none(make_token):
    assert decode_stream_token(make_token()) is None


MATRIX_USER_ID = uuid4()
MATRIX_WORKSPACE_ID = uuid4()
MATRIX_CALL_ID = uuid4()
MATRIX_EMAIL = "matrix@example.com"

TOKEN_MINTERS = {
    TokenTypeEnum.ACCESS: lambda: create_access_token(MATRIX_USER_ID, MATRIX_WORKSPACE_ID),
    TokenTypeEnum.REFRESH: lambda: create_refresh_token(MATRIX_USER_ID, 3, MATRIX_WORKSPACE_ID),
    TokenTypeEnum.RESET: lambda: create_reset_token(MATRIX_USER_ID, 3),
    TokenTypeEnum.VERIFY: lambda: create_verify_token(MATRIX_USER_ID, MATRIX_EMAIL),
    TokenTypeEnum.DEMO: lambda: create_demo_token(MATRIX_CALL_ID),
    TokenTypeEnum.STREAM: lambda: create_stream_token(MATRIX_CALL_ID),
}

TOKEN_DECODERS = {
    TokenTypeEnum.ACCESS: decode_token,
    TokenTypeEnum.REFRESH: decode_refresh_token,
    TokenTypeEnum.RESET: decode_reset_token,
    TokenTypeEnum.VERIFY: decode_verify_token,
    TokenTypeEnum.DEMO: decode_demo_token,
    TokenTypeEnum.STREAM: decode_stream_token,
}


def test_the_disguise_matrix_covers_every_token_type():
    assert set(TOKEN_MINTERS) == set(TokenTypeEnum)
    assert set(TOKEN_DECODERS) == set(TokenTypeEnum)


@pytest.mark.parametrize("minted", list(TokenTypeEnum))
@pytest.mark.parametrize("decoder", list(TokenTypeEnum))
def test_only_the_matching_decoder_accepts_a_token(minted, decoder):
    token = TOKEN_MINTERS[minted]()

    result = TOKEN_DECODERS[decoder](token)

    assert (result is not None) == (minted == decoder)


TOKEN_PAYLOAD_CLAIMS = {
    TokenTypeEnum.ACCESS: {"active_workspace_id": str(MATRIX_WORKSPACE_ID)},
    TokenTypeEnum.REFRESH: {"version": 3},
    TokenTypeEnum.RESET: {"version": 3},
    TokenTypeEnum.VERIFY: {"email": MATRIX_EMAIL},
    TokenTypeEnum.DEMO: {},
    TokenTypeEnum.STREAM: {},
}


def mint_with_subject(token_type, sub):
    payload = {"type": token_type, "exp": 9999999999, "iat": 1234567890, **TOKEN_PAYLOAD_CLAIMS[token_type]}
    if sub is not None:
        payload["sub"] = sub
    return jwt.encode(payload, CONFIG.SECRET_KEY, algorithm="HS256")


def test_the_subject_matrix_covers_every_token_type():
    assert set(TOKEN_PAYLOAD_CLAIMS) == set(TokenTypeEnum)


@pytest.mark.parametrize("sub", ["not-a-uuid", "", "../../etc/passwd", None])
@pytest.mark.parametrize("token_type", list(TokenTypeEnum))
def test_no_decoder_raises_on_an_unusable_subject(token_type, sub):
    token = mint_with_subject(token_type, sub)

    assert TOKEN_DECODERS[token_type](token) is None


def test_verify_token_rejects_a_malformed_subject_without_crashing():
    credentials = HTTPAuthorizationCredentials(
        scheme="Bearer",
        credentials=mint_with_subject(TokenTypeEnum.ACCESS, "not-a-uuid"),
    )

    with pytest.raises(HTTPException) as exc_info:
        verify_token(credentials)

    assert exc_info.value.status_code == 401
    assert "Недействительное содержимое токена" in exc_info.value.detail


def test_verify_token_rejects_a_malformed_active_workspace():
    token = jwt.encode(
        {"sub": str(MATRIX_USER_ID), "type": TokenTypeEnum.ACCESS, "active_workspace_id": "nope", "exp": 9999999999},
        CONFIG.SECRET_KEY,
        algorithm="HS256",
    )
    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)

    with pytest.raises(HTTPException) as exc_info:
        verify_token(credentials)

    assert exc_info.value.status_code == 401
    assert "Недействительное содержимое токена" in exc_info.value.detail
