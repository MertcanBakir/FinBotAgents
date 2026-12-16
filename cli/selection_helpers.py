"""Small shared selection operations."""


def matching_choice(options, default):
    """Return the matching option value or None."""
    return next((value for _, value in options if value == default), None)
