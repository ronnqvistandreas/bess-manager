"""Custom exception classes for BESS system components.

This module provides specific exception types to replace generic ValueError
usage with string-based error detection patterns.
"""


class BESSException(Exception):
    """Base exception for all BESS system components."""

    pass


class PriceDataUnavailableError(BESSException):
    """Raised when electricity price data is not available for the requested time period."""

    def __init__(self, date=None, message=None):
        if message is None:
            if date:
                message = f"No price data available for {date}"
            else:
                message = "Price data is not available"
        super().__init__(message)
        self.date = date


class SystemConfigurationError(BESSException):
    """Raised when there are configuration or system setup issues."""

    def __init__(self, component=None, message=None):
        if message is None:
            if component:
                message = f"Configuration error in {component}"
            else:
                message = "System configuration error"
        super().__init__(message)
        self.component = component


class HAStatisticsUnavailableError(BESSException):
    """Raised when HA Statistics API is unavailable or returns no data."""

    def __init__(self, message: str | None = None):
        super().__init__(message or "HA Statistics data is not available")


class BatteryUnresponsiveError(BESSException):
    """Describes a battery that stays idle although it is commanded to charge or discharge.

    Passed to the runtime failure tracker and logs as the alert detail; not raised.
    """

    def __init__(self, missed_periods: int):
        super().__init__(
            f"Battery power stayed near 0 W for {missed_periods} consecutive periods "
            "while charging or discharging was commanded. A battery restart may be "
            "needed; cold weather can also block charging."
        )
        self.missed_periods = missed_periods


class InvalidSafetyMarginError(BESSException):
    """Raised when the fuse safety margin is not a fraction of the fuse rating."""

    def __init__(self, value: float):
        super().__init__(
            f"safety_margin must be a fraction above 0 and at most 1 of the fuse "
            f"rating (for example 0.9 for 90%), got {value}"
        )
        self.value = value
