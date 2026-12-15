from __future__ import annotations


class ApiException(Exception):
    """An expected API failure that maps to a JSON error response."""

    def __init__(
        self,
        status_code: int,
        message: str,
        *,
        cell: str | None = None,
        row: int | None = None,
        column: int | None = None,
        suggested_name: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.cell = cell
        self.row = row
        self.column = column
        self.suggested_name = suggested_name

    def as_body(self) -> dict[str, object]:
        body: dict[str, object] = {"message": self.message}
        if self.cell is not None:
            body["cell"] = self.cell
        if self.row is not None:
            body["row"] = self.row
        if self.column is not None:
            body["column"] = self.column
        if self.suggested_name is not None:
            body["suggestedName"] = self.suggested_name
        from .timeutil import utc_now_iso

        body["timestamp"] = utc_now_iso()
        return body


def bad_request(message: str, **location: object) -> ApiException:
    return ApiException(400, message, **location)  # type: ignore[arg-type]


def not_found(message: str) -> ApiException:
    return ApiException(404, message)


def conflict(message: str, *, suggested_name: str | None = None) -> ApiException:
    return ApiException(409, message, suggested_name=suggested_name)


def service_unavailable(message: str) -> ApiException:
    return ApiException(503, message)


class ImportCellError(Exception):
    """A conversion/validation failure tied to an Excel cell."""

    def __init__(
        self,
        message: str,
        cell: str,
        row: int,
        column: int,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.cell = cell
        self.row = row
        self.column = column
