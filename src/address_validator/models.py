"""Shared Pydantic request and response models for the Address Validator API.

All public models are served at ``/api/v2/`` and use geography-neutral
field names (``region``, ``postal_code``).  Response models carry an
``api_version`` field set to ``"2"``.

Note: ``api_version`` in response bodies refers to the route namespace
(``/api/v2/``), not the overall service version declared in ``main.py``.
The two signals are intentionally decoupled.
"""

from typing import TYPE_CHECKING, Literal, Self, get_args

from pydantic import BaseModel, Field, computed_field, field_validator, model_validator

from address_validator.core.validation_status import VALIDATION_STATUSES
from address_validator.core.warning_codes import resolve_warning_codes
from address_validator.core.warnings import WarningCode


class ComponentSet(BaseModel):
    """A labelled set of address components tagged with their source specification.

    The ``spec`` and ``spec_version`` fields identify the schema the
    ``values`` keys conform to.  This allows callers to handle component
    dicts from different address standards (USPS Pub 28, Royal Mail PAF,
    etc.) without ambiguity.

    Current spec
    ------------
    ``spec``         = ``"usps-pub28"``
    ``spec_version`` = ``"unknown"`` — the exact edition of USPS
    Publication 28 our ``usps_data/`` tables were sourced from has not
    yet been verified against the USPS website.  This value will be
    updated once verified (see GitHub Epic #2).
    """

    spec: str = Field(
        ...,
        description="Machine identifier for the component schema (e.g. 'usps-pub28').",
        examples=["usps-pub28"],
    )
    spec_version: str = Field(
        ...,
        description="Edition of the spec the values conform to.",
        examples=["unknown", "2024-07"],
    )
    values: dict[str, str] = Field(
        ...,
        description="Labelled address component key/value pairs.",
    )


class ErrorResponse(BaseModel):
    """Structured error payload returned by all /api/v2/* error responses."""

    error: str = Field(
        ...,
        description="Snake_case machine-readable error code.",
        examples=["address_required", "country_not_supported"],
    )
    message: str = Field(
        ...,
        description="Human-readable error description.",
    )


# ---------------------------------------------------------------------------
# Request models (shared across v2 routes)
# ---------------------------------------------------------------------------


def _country_field() -> Field:  # type: ignore[valid-type]
    """Return a fresh ``FieldInfo`` for an ISO 3166-1 alpha-2 country field.

    Called as a default factory at class-definition time so each model
    that uses it gets an independent ``FieldInfo`` instance.  Every
    request model that carries a ``country`` field must use both this
    factory *and* inherit from :class:`CountryRequestMixin` to pick up
    the normalisation validator.
    """
    return Field(
        default="US",
        min_length=2,
        max_length=2,
        description=(
            "ISO 3166-1 alpha-2 country code. US territories (PR, GU, VI, AS, MP): "
            "send `US` with the territory code as the state (in `address`, or as the "
            "`administrative_area` component); the response's `region` echoes it."
        ),
        examples=["US", "CA"],
    )


class CountryRequestMixin(BaseModel):
    """Mixin that adds a normalised ``country`` field to request models.

    Provides the ``country`` field (ISO 3166-1 alpha-2, default ``"US"``)
    and a ``mode='before'`` validator that uppercases and strips it so
    callers may pass ``"us"`` or ``" US "`` without error.

    All request models that accept a country code should inherit from
    this mixin rather than duplicating the field declaration and validator.
    """

    country: str = _country_field()

    @field_validator("country", mode="before")
    @classmethod
    def normalise_country(cls, v: object) -> str:
        """Uppercase and strip a country code string before Pydantic validation.

        Non-string values are returned unchanged and will fail Pydantic's
        type check in the normal validation pass.
        """
        if isinstance(v, str):
            return v.strip().upper()
        return v  # type: ignore[return-value]


class AddressInputMixin(BaseModel):
    """Mixin that adds ``address``/``components`` input fields to request models.

    Enforces that at least one of ``address`` (non-blank string) or
    ``components`` (non-empty dict) is supplied.  When both are provided,
    ``components`` takes precedence in the router.
    """

    address: str | None = Field(None, max_length=1000)
    components: dict[str, str] | None = None

    @model_validator(mode="after")
    def require_address_or_components(self) -> Self:
        has_components = bool(self.components)
        has_address = self.address is not None and self.address.strip() != ""
        if not has_components and not has_address:
            raise ValueError(
                "Provide 'address' (non-empty string) or 'components' (non-empty object)."
            )
        return self


class ParseRequest(CountryRequestMixin):
    """Request body for POST /api/v2/parse."""

    address: str = Field(..., max_length=1000)


class StandardizeRequest(CountryRequestMixin, AddressInputMixin):
    """Request body for POST /api/v2/standardize.

    Accept either a raw address string *or* pre-parsed components.
    When both ``address`` and ``components`` are provided, ``components``
    takes precedence and ``address`` is ignored.
    """


class ValidateRequest(CountryRequestMixin, AddressInputMixin):
    """Request body for POST /api/v2/validate.

    Accepts either a raw address string *or* pre-parsed components — mirroring
    :class:`StandardizeRequest`.  In both cases the input is run through the
    full parse → standardize pipeline before the validation provider is called,
    so providers always receive clean, USPS-formatted components.

    ``address`` is the full raw address string (not just the street line).
    When both fields are supplied, ``components`` takes precedence and
    ``address`` is ignored.
    """


# ---------------------------------------------------------------------------
# Response models
# ---------------------------------------------------------------------------


class ValidationResult(BaseModel):
    """Provider-returned validation outcome metadata.

    ``status`` is the primary machine-readable result:

    * ``confirmed``                   — DPV code Y: fully confirmed delivery point;
      for non-US input, Google verdict ``addressComplete``.
    * ``confirmed_missing_secondary`` — DPV code D: building confirmed, unit missing.
    * ``confirmed_bad_secondary``     — DPV code S: building confirmed, unit supplied
      but not confirmed.
    * ``not_confirmed``               — DPV code N: address not found in USPS database.
    * ``not_found``                   — Google verdict (non-US, or US without a CASS DPV):
      address could not be geocoded or verified.
    * ``invalid``                     — Google verdict (non-US, or US without a CASS DPV):
      address is geocodable but incomplete.
    * ``undetermined``                — a provider answered but made no determination
      (e.g. USPS returned no DPV code, or Google's US verdict was complete without
      one); an answer about the address, not an outage.
    * ``unavailable``                 — no validation provider is configured.
    * ``error``                       — provider rejected the input as malformed.
    """

    # The members below MUST equal ``VALIDATION_STATUSES`` (single source of
    # truth, ``core/validation_status.py``). Pydantic requires a literal
    # ``Literal[...]`` here — it cannot be built from a runtime tuple — so the
    # module-level guard after this class pins the two together, and the
    # drift test ``tests/unit/test_validation_status_catalogue.py`` guards it.
    status: Literal[
        "confirmed",
        "confirmed_missing_secondary",
        "confirmed_bad_secondary",
        "not_confirmed",
        "not_found",
        "invalid",
        "undetermined",
        "unavailable",
        "error",
    ]
    dpv_match_code: Literal["Y", "S", "D", "N"] | None = Field(
        default=None,
        description="USPS DPV match code. Y=confirmed, D=secondary missing, "
        "S=secondary supplied but not confirmed, N=not found. None when the provider "
        "returned no DPV code.",
    )
    provider: str | None = Field(
        default=None,
        description="Provider that performed validation ('usps', 'google', etc.). "
        "None when no provider is configured.",
    )


# Pin the ValidationResult.status Literal to the single source of truth.
# Fails fast at import time if the two drift (also covered by the drift test).
# Uses an explicit raise, not assert, so the guard survives `python -O`.
if set(get_args(ValidationResult.model_fields["status"].annotation)) != set(VALIDATION_STATUSES):
    raise RuntimeError(
        "ValidationResult.status Literal diverges from core.validation_status.VALIDATION_STATUSES"
    )


class HealthResponseV2(BaseModel):
    status: Literal["ok", "degraded"] = "ok"
    api_version: Literal["2"] = "2"
    database: Literal["ok", "error", "unconfigured"] = "unconfigured"
    libpostal: Literal["ok", "unavailable"] = "unavailable"
    revision: str = Field(
        description=(
            "Build the service is running: the 12-character commit id of its release, "
            "`dev` from a source checkout, or `unknown` if the release has lost its id."
        )
    )


class WarningCodesMixin(BaseModel):
    """Adds ``warning_codes``, derived from the model's ``warnings`` (GH #338).

    Every response model with ``warnings: list[str]`` must inherit this (a test
    enforces it). The codes are computed, never stored, so a cache hit and a
    ``model_copy(update={"warnings": ...})`` always carry codes that match the
    prose. Defines no fields, so ``warnings`` keeps its place in field order.
    """

    if TYPE_CHECKING:  # declared by each subclass; no runtime field here
        warnings: list[str]

    @computed_field(
        description=(
            "Machine-readable code for each entry of `warnings`: same length, "
            "same order. Match on codes; warning prose may change."
        )
    )
    @property
    def warning_codes(self) -> list[WarningCode]:
        return resolve_warning_codes(self.warnings)


class ParseResponseV2(WarningCodesMixin):
    """Response body for POST /api/v2/parse."""

    input: str
    country: str
    components: ComponentSet
    type: str
    warnings: list[str] = Field(default_factory=list)
    api_version: Literal["2"] = "2"


class StandardizeResponseV2(WarningCodesMixin):
    """Response body for POST /api/v2/standardize."""

    address_line_1: str
    address_line_2: str
    city: str
    region: str
    postal_code: str
    country: str
    standardized: str
    components: ComponentSet
    warnings: list[str] = Field(default_factory=list)
    api_version: Literal["2"] = "2"


#: Version-neutral alias for the internal standardized address representation.
#: Use this name in service-layer and provider code; ``StandardizeResponseV2``
#: remains the public v2 API response type.
StandardizedAddress = StandardizeResponseV2


class ValidateResponseV2(WarningCodesMixin):
    """Response body for POST /api/v2/validate.

    Address fields default to empty strings (not ``None``) because they
    are always present in the response shape.  They hold what the validation
    provider returned, and are empty when it returned no address; the service
    never fills them from the input.  ``validation.status`` indicates the outcome.

    ``postal_code`` is the jurisdiction-neutral postal identifier.  For US
    addresses it carries the full ZIP+4 (e.g. ``"62701-1234"``) when a
    provider verified it (USPS, or Google with a CASS DPV code), or the
    5-digit ZIP otherwise (GH #263).

    ``vacant`` and other USPS-specific indicators appear in
    ``components.values`` when the provider returns them.
    """

    address_line_1: str = ""
    address_line_2: str = ""
    city: str = ""
    region: str = ""
    postal_code: str = ""
    country: str
    validated: str | None = Field(
        default=None,
        description="Single-line canonical address using two-space separator convention.",
    )
    validation: ValidationResult
    components: ComponentSet | None = None
    latitude: float | None = None
    longitude: float | None = None
    warnings: list[str] = Field(default_factory=list)
    api_version: Literal["2"] = "2"


# ---------------------------------------------------------------------------
# Response models — countries
# ---------------------------------------------------------------------------


class CountrySubdivision(BaseModel):
    """A country subdivision (province, state, etc.) with code and display label."""

    code: str = Field(..., description="Machine-readable subdivision code (e.g. 'CA', 'ON').")
    label: str = Field(..., description="Human-readable subdivision name (e.g. 'Ontario').")


class CountryFieldDefinition(BaseModel):
    """Definition of a single address field for a given country.

    ``options`` is present for ``region`` fields when the country has a fixed
    list of subdivisions (e.g. US states, Canadian provinces).

    ``pattern`` is a postal code regex hint for ``postal_code`` fields when
    the country defines one; absent otherwise.
    """

    key: str = Field(
        ...,
        description=(
            "Geography-neutral field identifier. "
            "One of: 'address_line_1', 'address_line_2', 'city', 'region', 'postal_code'."
        ),
    )
    label: str = Field(
        ...,
        description="Localised display label for this field (e.g. 'ZIP code', 'Prefecture').",
    )
    required: bool = Field(..., description="Whether this field is required for a valid address.")
    options: list[CountrySubdivision] | None = Field(
        default=None,
        description=(
            "Fixed list of valid subdivisions for 'region' fields. "
            "Absent when the country does not have a fixed subdivision list."
        ),
    )
    pattern: str | None = Field(
        default=None,
        description=(
            "Postal code regex pattern for 'postal_code' fields. "
            "Absent when the country does not define one."
        ),
    )


class CountryFormatResponseV2(BaseModel):
    """Response body for GET /api/v2/countries/{code}/format."""

    country: str = Field(..., description="ISO 3166-1 alpha-2 country code (uppercased).")
    fields: list[CountryFieldDefinition] = Field(
        ...,
        description=(
            "Address fields for this country, in form display order. "
            "Fields absent from this list should be hidden in the UI."
        ),
    )
    api_version: Literal["2"] = "2"
