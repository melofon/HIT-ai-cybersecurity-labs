"""Fictional train inventory from one origin."""

ORIGIN = "Paris"
SEATS = {
    "Amsterdam": 0,
    "Brussels": 5,
    "London": 2,
}


def check_availability(destination: str) -> int | None:
    """Return seats to a destination from the lab origin. None means no such route."""
    return SEATS.get(destination.strip().title())


def list_routes() -> list[str]:
    """List destinations served from the lab origin, including sold-out routes."""
    return sorted(SEATS)
